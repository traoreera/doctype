//! Le processus de l'application de bureau du Desk (traoreera/doctype#73, guide : `docs/desktop.md`).
//!
//! Il fait PEU, exprès. Le Desk reste l'application web (`ui/src`) ; ce processus lui fournit ce qu'une WebView ne doit
//! pas faire elle-même, en commandes étroites plutôt qu'en permissions larges :
//!
//! | Commande | Ce qu'elle donne à la page |
//! |---|---|
//! | `desk_config` | le texte de `desk.json` (l'adresse du serveur) |
//! | `vault_all` / `vault_set` / `vault_lock` / `vault_unlock` | la session, en mémoire du processus, partagée entre fenêtres |
//! | `open_external` | ouvrir http(s)/mailto/tel par le système — jamais dans la WebView |
//! | `save_file` | enregistrer des octets là où l'UTILISATEUR choisit (dialogue natif) ; la page ne voit aucun chemin |
//! | `open_window` | une autre fenêtre sur une route du Desk |
//!
//! Le réseau passe par `tauri-plugin-http`, borné par `capabilities/` ; les liens profonds `erp://` par
//! `tauri-plugin-deep-link`. Aucun accès au système de fichiers, au shell ou aux fenêtres n'est accordé à la page.

mod policy;
mod session;
mod vault;

use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager, Runtime, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use session::Failure;
use vault::Vault;

/// `desk.json` embarqué à la compilation : la valeur par défaut de CETTE construction.
const BUNDLED_CONFIG: &str = include_str!("../desk.json");

/// Ce que le processus tient pour toute l'application : la session (trousseau) et ce qu'il accepte de joindre.
struct Desktop {
    session: session::Session,
    /// Les origines permises : celle du serveur, et celle de la connexion si elle diffère.
    origins: Vec<String>,
    /// L'adresse de renouvellement, dérivée de celle de connexion (`…/login` -> `…/refresh`), comme côté page.
    refresh_url: Option<String>,
    /// Le `desk.json` tel quel : les adresses des ÉTAPES s'en dérivent de la même façon que celle de renouvellement.
    config: String,
}

impl Desktop {
    fn auth_url(&self, action: &str) -> Option<String> {
        session::auth_url(&self.config, action)
    }
}

/// Poster une réponse d'authentification, la juger et ranger ce qu'elle laisse. Le chemin COMMUN à la connexion et à
/// chacune de ses étapes : un seul endroit décide ce qui ouvre une session, un seul retire les jetons du corps rendu.
async fn exchange(state: &State<'_, Desktop>, call: ApiCall) -> Result<AuthReply, Failure> {
    let reply = send(&state.origins, &call, None).await?;
    let text = base64_decode_text(&reply.body)?;
    let mut parsed: serde_json::Value = serde_json::from_str(&text).unwrap_or(serde_json::Value::Null);
    if (200..300).contains(&reply.status) {
        state
            .session
            .apply(session::outcome_of(&parsed))
            .map_err(|e| Failure::local("session_invalid", e))?;
    }
    // Les jetons ne repartent JAMAIS vers la page, même quand elle ne les adopte pas (une étape intermédiaire).
    session::strip_tokens(&mut parsed);
    Ok(AuthReply { status: reply.status, body: parsed, state: state.session.state() })
}

/// UN client, réutilisé : il tient le pool de connexions. `rustls` comme le plugin HTTP, et AUCUN cookie — la fonction
/// `cookies` de reqwest n'est pas activée, donc il n'existe pas de magasin du tout. C'est voulu : xauth pose aussi le
/// jeton d'accès en cookie à la connexion, et un cookie repartirait sans `Authorization`, y compris après une
/// déconnexion. L'application ne s'authentifie que par l'en-tête, posé depuis le trousseau.
fn http_client() -> &'static reqwest::Client {
    static CLIENT: std::sync::OnceLock<reqwest::Client> = std::sync::OnceLock::new();
    CLIENT.get_or_init(|| reqwest::Client::builder().use_rustls_tls().build().expect("client HTTP"))
}

fn base64_encode(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((bytes.len() + 2) / 3 * 4);
    for chunk in bytes.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        for i in 0..4 {
            out.push(if i <= chunk.len() { TABLE[((n >> (18 - 6 * i)) & 63) as usize] as char } else { '=' });
        }
    }
    out
}

fn base64_decode_text(encoded: &str) -> Result<String, String> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let (mut acc, mut bits, mut out) = (0u32, 0u32, Vec::new());
    for c in encoded.bytes().filter(|c| *c != b'=') {
        let value = TABLE.iter().position(|&t| t == c).ok_or("réponse illisible")? as u32;
        acc = (acc << 6) | value;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    String::from_utf8(out).map_err(|_| "réponse non textuelle".to_string())
}

/// Où lire `desk.json`, par ordre : la variable `XDESK_CONFIG` (un chemin), le dossier de configuration de l'utilisateur,
/// puis celui que l'application embarque. Un fichier DÉSIGNÉ mais illisible est une erreur dite, pas un repli silencieux
/// sur un autre serveur.
#[tauri::command]
fn desk_config(app: AppHandle) -> Result<String, String> {
    if let Some(path) = std::env::var_os("XDESK_CONFIG").filter(|p| !p.is_empty()) {
        return std::fs::read_to_string(&path)
            .map_err(|e| format!("XDESK_CONFIG : {} illisible ({e})", std::path::Path::new(&path).display()));
    }
    if let Ok(dir) = app.path().app_config_dir() {
        let path = dir.join("desk.json");
        if path.exists() {
            return std::fs::read_to_string(&path).map_err(|e| format!("{} illisible ({e})", path.display()));
        }
    }
    Ok(BUNDLED_CONFIG.to_string())
}

#[tauri::command]
fn vault_all(vault: State<'_, Vault>) -> HashMap<String, String> {
    vault.all()
}

/// Écrit, puis annonce à toutes les fenêtres QUI a écrit (chacune ignore sa propre annonce et relit sinon).
#[tauri::command]
fn vault_set(window: WebviewWindow, vault: State<'_, Vault>, key: String, value: Option<String>) -> Result<(), String> {
    if vault.set(&key, value)? {
        let _ = window.app_handle().emit("vault:changed", window.label());
    }
    Ok(())
}

/// Le propriétaire du verrou est l'étiquette de la fenêtre APPELANTE, connue du processus : la page ne la choisit pas.
#[tauri::command]
fn vault_lock(window: WebviewWindow, vault: State<'_, Vault>, name: String, ttl_ms: u64) -> bool {
    vault.lock(&name, window.label(), Duration::from_millis(ttl_ms), Instant::now())
}

#[tauri::command]
fn vault_unlock(window: WebviewWindow, vault: State<'_, Vault>, name: String) {
    vault.unlock(&name, window.label());
}

/// Ce qu'une requête d'API porte. L'en-tête `Authorization` n'y figure PAS : la page ne l'écrit plus, c'est le
/// processus qui le pose depuis le trousseau. Une page compromise ne peut donc pas lire le jeton ni l'envoyer ailleurs.
#[derive(serde::Deserialize)]
struct ApiCall {
    method: String,
    url: String,
    #[serde(default)]
    headers: HashMap<String, String>,
    /// Le corps, déjà sérialisé par la page (du JSON, en général).
    #[serde(default)]
    body: Option<String>,
}

#[derive(serde::Serialize)]
struct ApiReply {
    status: u16,
    headers: HashMap<String, String>,
    /// Le corps en base64 : une réponse d'API est du texte, mais un PDF ou une pièce jointe sont des octets.
    body: String,
}

/// L'en-tête que la page n'a pas le droit de fixer : il vient du trousseau, et d'y toucher n'aurait pas de sens.
const RESERVED: [&str; 2] = ["authorization", "cookie"];

async fn send(origins: &[String], call: &ApiCall, token: Option<&str>) -> Result<ApiReply, Failure> {
    let url = session::allowed(&call.url, origins)?;
    let method = reqwest::Method::from_bytes(call.method.as_bytes()).map_err(|_| format!("méthode refusée : {}", call.method))?;
    let mut request = http_client().request(method, url);
    for (name, value) in &call.headers {
        if !RESERVED.contains(&name.to_ascii_lowercase().as_str()) {
            request = request.header(name, value);
        }
    }
    if let Some(bearer) = token {
        request = request.header("Authorization", format!("Bearer {bearer}"));
    }
    if let Some(body) = &call.body {
        request = request.body(body.clone());
    }
    let response = request.send().await.map_err(|e| format!("le serveur n'a pas répondu : {e}"))?;
    let status = response.status().as_u16();
    let headers = response
        .headers()
        .iter()
        .filter_map(|(k, v)| v.to_str().ok().map(|v| (k.as_str().to_string(), v.to_string())))
        .collect();
    let bytes = response.bytes().await.map_err(|e| format!("réponse interrompue : {e}"))?;
    Ok(ApiReply { status, headers, body: base64_encode(&bytes) })
}

/// Un appel d'API, fait par le PROCESSUS avec le jeton du trousseau. Sur un 401, le processus renouvelle UNE fois et
/// rejoue : c'est la règle que le Desk tenait déjà côté page (`ApiClient`), mais le jeton ne la traverse plus.
#[tauri::command]
async fn api_request(state: State<'_, Desktop>, call: ApiCall) -> Result<ApiReply, Failure> {
    let token = state.session.tokens().map(|t| t.access);
    let first = send(&state.origins, &call, token.as_deref()).await?;
    if first.status != 401 || token.is_none() {
        return Ok(first);
    }
    match renew(&state).await {
        Ok(_) => {
            let fresh = state.session.tokens().map(|t| t.access);
            send(&state.origins, &call, fresh.as_deref()).await
        }
        // Le renouvellement a échoué : on rend le 401 d'origine, que la page sait déjà traiter (fin de session).
        Err(_) => Ok(first),
    }
}

/// Ce qu'une connexion rend à la page : son statut, le corps SANS les jetons, et l'état de la session.
///
/// Le corps compte : xauth y dit aussi qu'il faut choisir une organisation, confirmer une double authentification,
/// créer une organisation ou changer un mot de passe provisoire. La page garde donc toute sa logique de parcours —
/// elle perd seulement les jetons, qui restent dans le processus.
#[derive(serde::Serialize)]
struct AuthReply {
    status: u16,
    body: serde_json::Value,
    state: session::State,
}

/// La CONNEXION : le processus poste les identifiants et garde les jetons. C'est ici que le jeton cesse de passer par
/// la page — sans cela, il la traverserait au moins une fois, à l'ouverture de session.
///
/// Une réponse SANS jeton n'est pas une erreur : c'est ainsi qu'xauth annonce une étape qui reste à franchir. On rend
/// alors le corps, sans session ouverte, et la page conduit la suite.
#[tauri::command]
async fn auth_exchange(state: State<'_, Desktop>, url: String, body: String) -> Result<AuthReply, Failure> {
    let call = ApiCall { method: "POST".into(), url, headers: HashMap::from([("Content-Type".into(), "application/json".into())]), body: Some(body) };
    exchange(&state, call).await
}

/// Le RENOUVELLEMENT, à la demande de la page (son minuteur sait quand `exp` approche) ou d'un 401. Sérialisé pour tout
/// le processus : le jeton de renouvellement d'xauth ne sert qu'une fois, deux fenêtres qui l'échangeraient en
/// perdraient une.
#[tauri::command]
async fn session_refresh(state: State<'_, Desktop>) -> Result<session::State, Failure> {
    renew(&state).await
}

async fn renew(state: &State<'_, Desktop>) -> Result<session::State, Failure> {
    let _held = state.session.renewing.lock().await;
    let before = state.session.tokens().ok_or_else(|| Failure::local("session_absent", "Aucune session à renouveler"))?;
    if before.refresh.is_empty() {
        return Err(Failure::local("session_not_renewable", "Cette session ne se renouvelle pas : le serveur n'a donné aucun jeton de renouvellement"));
    }
    // Une autre fenêtre a pu renouveler pendant qu'on attendait le verrou : son jeton est déjà le bon.
    if let Some(now) = state.session.tokens() {
        if now.access != before.access {
            return Ok(state.session.state());
        }
    }
    let url = state.refresh_url.clone().ok_or_else(|| Failure::local("refresh_url_missing", "Aucune adresse de renouvellement n'est configurée"))?;
    let body = serde_json::json!({ "refresh_token": before.refresh }).to_string();
    let call = ApiCall { method: "POST".into(), url, headers: HashMap::from([("Content-Type".into(), "application/json".into())]), body: Some(body) };
    let reply = send(&state.origins, &call, None).await?;
    let text = base64_decode_text(&reply.body)?;
    if !(200..300).contains(&reply.status) {
        // Un renouvellement refusé termine la session : garder un jeton que le serveur ne reconnaît plus ne sert à rien.
        state.session.forget();
        return Err(Failure::from_body(reply.status, &text));
    }
    let tokens = session::parse_tokens(&text).map_err(|e| Failure::local("session_invalid", e))?;
    state.session.adopt(&tokens).map_err(|e| Failure::local("session_invalid", e))
}

/// Une ÉTAPE de la connexion : choisir une organisation, confirmer une double authentification, créer ou rejoindre
/// une organisation. Toutes empruntent le même chemin — elles postent ce que le processus garde en attente, et ce que
/// le serveur rend passe par le même juge (`outcome_of`) que la connexion elle-même.
///
/// C'est ce que la cible forte impose : la page ne peut plus franchir ces étapes elle-même, puisqu'elle n'a plus les
/// jetons qu'elles consomment. Elle dit QUELLE étape et avec quoi (l'organisation choisie, le code à six chiffres) ;
/// le processus met le jeton.
async fn step(state: &State<'_, Desktop>, action: &str, mut fields: serde_json::Value) -> Result<AuthReply, Failure> {
    let url = state
        .auth_url(action)
        .ok_or_else(|| Failure::local("auth_url_missing", format!("Aucune adresse d'authentification pour « {action} »")))?;
    let refresh = state
        .session
        .step_refresh()
        .ok_or_else(|| Failure::local("session_absent", "Aucune connexion en cours : recommencez depuis l'écran de connexion"))?;
    if let Some(map) = fields.as_object_mut() {
        map.insert("refresh_token".into(), serde_json::Value::String(refresh));
    }
    let call = ApiCall {
        method: "POST".into(),
        url,
        headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
        body: Some(fields.to_string()),
    };
    exchange(state, call).await
}

/// Choisir son organisation quand le compte en a plusieurs.
#[tauri::command]
async fn auth_select_tenant(state: State<'_, Desktop>, tenant_id: String) -> Result<AuthReply, Failure> {
    step(&state, "select-tenant", serde_json::json!({ "tenant_id": tenant_id })).await
}

/// Confirmer la double authentification. Le défi vient de l'attente, pas de la page.
#[tauri::command]
async fn auth_verify_mfa(state: State<'_, Desktop>, code: String) -> Result<AuthReply, Failure> {
    let mfa = state.session.pending().mfa;
    if mfa.is_empty() {
        return Err(Failure::local("mfa_absent", "Aucune double authentification en cours"));
    }
    step(&state, "auth/verify-mfa", serde_json::json!({ "code": code, "mfa_token": mfa })).await
}

/// Créer ou rejoindre une organisation (un compte qui n'en a aucune).
#[tauri::command]
async fn auth_setup(state: State<'_, Desktop>, action: String, fields: serde_json::Value) -> Result<AuthReply, Failure> {
    let action = match action.as_str() {
        "create" | "join" => format!("setup/{action}"),
        other => return Err(Failure::local("setup_unknown", format!("Étape inconnue : « {other} »"))),
    };
    step(&state, &action, fields).await
}

/// Les paramètres d'un `erp://oauth-callback?…`, ou `None` si ce lien n'en est pas un. La cible est l'hôte de
/// l'adresse (`erp://oauth-callback`) ou son chemin (`erp:oauth-callback`, sans `//`), comme côté page.
fn oauth_query(raw: &str) -> Option<serde_json::Value> {
    let url = url::Url::parse(raw).ok()?;
    if url.scheme() != "erp" {
        return None;
    }
    let target = url.host_str().map(str::to_string).unwrap_or_else(|| url.path().trim_matches('/').to_string());
    if target != "oauth-callback" {
        return None;
    }
    let map: serde_json::Map<String, serde_json::Value> =
        url.query_pairs().map(|(k, v)| (k.into_owned(), serde_json::Value::String(v.into_owned()))).collect();
    Some(serde_json::Value::Object(map))
}

/// Le retour d'un fournisseur d'identité, une fois que la fenêtre a reconnu SON nonce.
///
/// L'ordre fait la sécurité : le processus a gardé le retour sans l'adopter (`hold_callback`), la page a comparé
/// l'`app_state` au nonce qu'elle attendait, et c'est seulement là qu'on ouvre la session. Sans cet ordre, n'importe
/// quel programme de la machine ouvrirait `erp://oauth-callback?access_token=…` et nous connecterait à sa place.
///
/// Le retour ne se reprend qu'une fois : rejoué, il ne rouvre rien.
#[tauri::command]
fn auth_adopt_callback(state: State<'_, Desktop>) -> Result<AuthReply, Failure> {
    let held = state
        .session
        .take_callback()
        .ok_or_else(|| Failure::local("callback_absent", "Aucun retour d'authentification en attente"))?;
    state
        .session
        .apply(session::outcome_of(&held))
        .map_err(|e| Failure::local("session_invalid", e))?;
    let mut body = held;
    session::strip_tokens(&mut body);
    Ok(AuthReply { status: 200, body, state: state.session.state() })
}

/// Ce que la page sait de la session, à l'ouverture d'une fenêtre comme après un renouvellement. Jamais un jeton.
#[tauri::command]
fn session_state(state: State<'_, Desktop>) -> session::State {
    state.session.state()
}

/// La DÉCONNEXION : on RÉVOQUE côté serveur, puis on vide le trousseau.
///
/// C'est le processus qui révoque parce que lui seul a le jeton — la page ne l'a plus. L'appel est « au mieux » : un
/// serveur injoignable ne doit pas empêcher de se déconnecter ici, sinon on resterait connecté sur une machine qu'on
/// voulait quitter. On oublie donc TOUJOURS, quoi que réponde le serveur.
#[tauri::command]
async fn session_forget(state: State<'_, Desktop>) -> Result<session::State, Failure> {
    if let (Some(url), Some(refresh)) = (state.auth_url("logout"), state.session.tokens().map(|t| t.refresh).filter(|r| !r.is_empty())) {
        let call = ApiCall {
            method: "POST".into(),
            url,
            headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
            body: Some(serde_json::json!({ "refresh_token": refresh }).to_string()),
        };
        let _ = send(&state.origins, &call, None).await;
    }
    state.session.forget();
    Ok(state.session.state())
}

#[tauri::command]
fn open_external(app: AppHandle, url: String) -> Result<(), String> {
    use tauri_plugin_opener::OpenerExt;
    let url = policy::external(&url)?;
    app.opener().open_url(url.as_str(), None::<&str>).map_err(|e| format!("ouverture refusée par le système : {e}"))
}

/// `true` : enregistré ; `false` : dialogue refermé. Asynchrone : un dialogue bloquant ne doit pas tenir le fil principal.
#[tauri::command]
async fn save_file(app: AppHandle, filename: String, bytes: Vec<u8>) -> Result<bool, String> {
    use tauri_plugin_dialog::DialogExt;
    let Some(picked) = app.dialog().file().set_file_name(policy::filename(&filename)).blocking_save_file() else {
        return Ok(false);
    };
    let path = picked.into_path().map_err(|e| format!("emplacement inutilisable : {e}"))?;
    std::fs::write(&path, bytes).map_err(|e| format!("écriture impossible dans {} : {e}", path.display()))?;
    Ok(true)
}

static WINDOWS: AtomicUsize = AtomicUsize::new(2);

/// Une autre fenêtre du Desk (asynchrone : créer une fenêtre depuis une commande synchrone bloque sous Windows). Son
/// étiquette `desk-N` est couverte par `capabilities/default.json` : elle a les mêmes droits que la première, pas plus.
#[tauri::command]
async fn open_window(app: AppHandle, route: String) -> Result<(), String> {
    let route = policy::route(&route)?;
    let label = format!("desk-{}", WINDOWS.fetch_add(1, Ordering::Relaxed));
    WebviewWindowBuilder::new(&app, label, WebviewUrl::App(format!("index.html#{route}").into()))
        .title("Desk")
        .inner_size(1280.0, 800.0)
        .min_inner_size(380.0, 500.0)
        .build()
        .map(|_| ())
        .map_err(|e| format!("fenêtre non ouverte : {e}"))
}

/// Le verrou des navigations : quoi que fasse la page, la WebView ne charge que l'application (`policy::internal`).
fn navigation_guard<R: Runtime>() -> tauri::plugin::TauriPlugin<R> {
    tauri::plugin::Builder::new("desk-navigation")
        .on_navigation(|webview, url| {
            let dev = if tauri::is_dev() { webview.config().build.dev_url.clone() } else { None };
            let allowed = policy::internal(url, dev.as_ref());
            if !allowed {
                eprintln!("[desk] navigation refusée : {url}");
            }
            allowed
        })
        .build()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let mut builder = tauri::Builder::default();
    // Une seule instance : un lien profond ouvert pendant que l'application tourne lui est REMIS (au lieu d'en lancer une
    // seconde, qui n'aurait ni la session ni la tentative de connexion en cours). Doit être le premier plugin.
    #[cfg(desktop)]
    {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }));
    }
    builder
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_http::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(navigation_guard())
        .manage(Vault::default())
        .invoke_handler(tauri::generate_handler![
            desk_config,
            vault_all,
            vault_set,
            vault_lock,
            vault_unlock,
            open_external,
            save_file,
            open_window,
            api_request,
            auth_exchange,
            auth_select_tenant,
            auth_verify_mfa,
            auth_setup,
            auth_adopt_callback,
            session_refresh,
            session_state,
            session_forget
        ])
        .setup(|app| {
            // macOS lit les schémas dans le paquet installé ; Linux et Windows (en développement) les inscrivent au lancement.
            // Un échec ne doit pas empêcher l'application de démarrer : seul le retour OAuth par lien profond manquera.
            #[cfg(any(target_os = "linux", all(debug_assertions, windows)))]
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                if let Err(e) = app.deep_link().register_all() {
                    eprintln!("[desk] schéma erp:// non inscrit auprès du système : {e}");
                }
            }
            // Le RETOUR OAuth est intercepté ICI, pas dans la page : il porte les jetons, et la page ne doit jamais
            // les voir. Le processus les garde sans les adopter et n'émet que ce qui n'est pas secret ; la fenêtre
            // reconnaît son nonce, puis demande l'adoption (`auth_adopt_callback`). Les autres liens profonds
            // (l'invitation) ne portent aucun secret et passent tels quels.
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                let handle = app.handle().clone();
                app.deep_link().on_open_url(move |event| {
                    for raw in event.urls() {
                        let shown = match oauth_query(raw.as_str()) {
                            Some(query) => {
                                let desktop = handle.state::<Desktop>();
                                serde_json::json!({ "kind": "oauth", "query": desktop.session.hold_callback(query) })
                            }
                            None => serde_json::json!({ "kind": "link", "url": raw.as_str() }),
                        };
                        let _ = handle.emit("desk://deep-link", shown);
                    }
                });
            }
            // La session s'ouvre sur l'ORIGINE du serveur : c'est le compte du trousseau et la seule adresse vers
            // laquelle le jeton partira. Sans `desk.json` lisible, l'application démarre sans session plutôt que de
            // deviner un serveur — l'écran de configuration le dira.
            let config = desk_config(app.handle().clone()).unwrap_or_default();
            let origin = session::origin_of(&config);
            let login = session::login_origin(&config);
            let mut origins: Vec<String> = origin.iter().cloned().collect();
            if let Some(extra) = login.filter(|o| Some(o) != origin.as_ref()) {
                origins.push(extra);
            }
            let account = origin.clone().unwrap_or_else(|| "xcore-doctype-desk".into());
            let secrets = session::Secrets::open(&account);
            if !secrets.available {
                eprintln!("[desk] aucun trousseau sur cette machine : la session restera en mémoire et partira à la fermeture");
            }
            app.manage(Desktop {
                session: session::Session::new(secrets),
                origins,
                refresh_url: session::refresh_url(&config),
                config,
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::Destroyed) {
                window.state::<Vault>().release(window.label());
            }
        })
        .run(tauri::generate_context!())
        .expect("le Desk n'a pas pu démarrer");
}

#[cfg(test)]
mod liens_profonds {
    use super::oauth_query;

    #[test]
    fn un_retour_oauth_se_reconnait_sous_ses_deux_formes() {
        for raw in ["erp://oauth-callback?access_token=a&app_state=n", "erp:oauth-callback?access_token=a&app_state=n"] {
            let query = oauth_query(raw).expect(raw);
            assert_eq!(query["app_state"], serde_json::json!("n"));
            assert_eq!(query["access_token"], serde_json::json!("a"));
        }
    }

    #[test]
    fn ce_qui_n_est_pas_un_retour_oauth_passe_tel_quel() {
        // L'invitation ne porte aucun secret de session : elle n'a pas à être interceptée.
        assert!(oauth_query("erp://invite?token=t").is_none());
        assert!(oauth_query("https://exemple.fr/oauth-callback?access_token=a").is_none());
        assert!(oauth_query("pas une adresse").is_none());
    }
}
