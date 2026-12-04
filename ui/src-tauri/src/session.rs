//! Les jetons de la session : dans le TROUSSEAU de l'OS, et jamais dans la WebView.
//!
//! Décision (24 nov. 2026) qui remplace celle de traoreera/doctype#73 (« mémoire du processus, jamais sur disque ») :
//! une application de bureau garde sa session d'un lancement à l'autre, et c'est le trousseau de l'OS — Secret Service
//! sous Linux, Keychain sous macOS, Credential Manager sous Windows — qui sait tenir un secret sur disque.
//!
//! Le point qui compte n'est pas la persistance mais QUI détient le jeton : la page ne le voit plus. Rust le garde, pose
//! lui-même l'en-tête `Authorization` et ne rend au Desk que les CLAIMS, qui ne sont pas secrètes (le `sub`, le tenant,
//! l'échéance : la charge utile d'un JWT, lisible par quiconque le possède déjà). Une page compromise — une extension
//! D28, un XSS — ne peut donc plus lire le jeton ni le rejouer ailleurs : elle ne peut qu'appeler l'API sous l'origine
//! autorisée, ce que le processus vérifie de son côté.
//!
//! SANS trousseau (Linux sans Secret Service, intégration continue, le test de fumée sous Xvfb), on retombe sur la
//! mémoire du processus — l'ancien comportement — et on le DIT (`Secrets::available`), pour que personne ne croie sa
//! session gardée alors qu'elle partira à la fermeture.
//!
//! Aucune dépendance à Tauri ici : ce module se teste seul (`cargo test`).

use std::collections::HashMap;
use std::sync::Mutex;

/// Le nom sous lequel l'application range ses secrets dans le trousseau. Le COMPTE est l'origine du serveur : deux
/// serveurs (production, recette) sont deux sessions, et se déconnecter de l'un ne touche pas l'autre.
const SERVICE: &str = "xcore-doctype-desk";
/// Un jeton d'xauth tient largement là-dedans ; au-delà, ce n'est pas un jeton.
const MAX_TOKEN: usize = 8 * 1024;

/// Ce que le trousseau garde pour une origine : le jeton d'accès et celui de renouvellement.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct Tokens {
    pub access: String,
    /// Vide quand le serveur n'en donne pas (un jeton de développement collé à la main ne se renouvelle pas).
    #[serde(default)]
    pub refresh: String,
}

impl Tokens {
    fn check(&self) -> Result<(), String> {
        if self.access.is_empty() {
            return Err("jeton d'accès vide".into());
        }
        if self.access.len() > MAX_TOKEN || self.refresh.len() > MAX_TOKEN {
            return Err(format!("jeton refusé : plus de {MAX_TOKEN} octets"));
        }
        Ok(())
    }
}

/// Où les jetons sont réellement rangés. Le repli mémoire n'est pas un mode dégradé honteux : c'est l'ancien
/// comportement, annoncé comme tel.
pub trait Backend: Send + Sync {
    fn read(&self, account: &str) -> Option<String>;
    fn write(&self, account: &str, value: &str) -> Result<(), String>;
    fn clear(&self, account: &str);
}

/// Le trousseau de l'OS.
pub struct Keyring;

impl Backend for Keyring {
    fn read(&self, account: &str) -> Option<String> {
        keyring::Entry::new(SERVICE, account).ok()?.get_password().ok()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        keyring::Entry::new(SERVICE, account)
            .map_err(|e| e.to_string())?
            .set_password(value)
            .map_err(|e| e.to_string())
    }

    fn clear(&self, account: &str) {
        if let Ok(entry) = keyring::Entry::new(SERVICE, account) {
            let _ = entry.delete_credential(); // déjà absent : rien à faire
        }
    }
}

/// Le repli : la mémoire du processus. La session part à la fermeture, comme avant le trousseau.
#[derive(Default)]
pub struct Memory(Mutex<HashMap<String, String>>);

impl Backend for Memory {
    fn read(&self, account: &str) -> Option<String> {
        self.0.lock().expect("coffre").get(account).cloned()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        self.0.lock().expect("coffre").insert(account.to_string(), value.to_string());
        Ok(())
    }

    fn clear(&self, account: &str) {
        self.0.lock().expect("coffre").remove(account);
    }
}

pub struct Secrets {
    backend: Box<dyn Backend>,
    /// L'origine du serveur : le compte sous lequel le trousseau range cette session.
    account: String,
    /// Le trousseau de l'OS répond-il ? Faux = repli mémoire, et le Desk l'annonce.
    pub available: bool,
}

impl Secrets {
    /// Ouvre le trousseau pour cette origine, ou retombe en mémoire s'il ne répond pas. On ÉCRIT pour s'en assurer :
    /// sous Linux, construire une entrée réussit même sans Secret Service, et l'échec n'apparaîtrait qu'à la connexion.
    pub fn open(account: &str) -> Self {
        let probe = Keyring;
        match probe.write(account, "") {
            Ok(()) => {
                probe.clear(account);
                Self { backend: Box::new(Keyring), account: account.to_string(), available: true }
            }
            Err(_) => Self { backend: Box::new(Memory::default()), account: account.to_string(), available: false },
        }
    }

    #[cfg(test)]
    pub fn with_backend(backend: Box<dyn Backend>, account: &str, available: bool) -> Self {
        Self { backend, account: account.to_string(), available }
    }

    pub fn load(&self) -> Option<Tokens> {
        let raw = self.backend.read(&self.account)?;
        serde_json::from_str(&raw).ok()
    }

    pub fn save(&self, tokens: &Tokens) -> Result<(), String> {
        tokens.check()?;
        let raw = serde_json::to_string(tokens).map_err(|e| e.to_string())?;
        self.backend.write(&self.account, &raw)
    }

    pub fn clear(&self) {
        self.backend.clear(&self.account);
    }
}

/// La charge utile d'un JWT, telle quelle. On ne VÉRIFIE pas la signature : le serveur est l'autorité, et ces valeurs
/// ne servent au Desk qu'à s'afficher (le nom, l'organisation) et à savoir quand renouveler. Un jeton illisible rend
/// `None`, et le Desk se comporte comme s'il n'y avait pas de session.
pub fn claims(token: &str) -> Option<serde_json::Value> {
    let payload = token.split('.').nth(1)?;
    let bytes = base64_url(payload)?;
    serde_json::from_slice(&bytes).ok()
}

/// base64url sans remplissage, tel que l'écrit un JWT.
fn base64_url(input: &str) -> Option<Vec<u8>> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = Vec::with_capacity(input.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in input.bytes() {
        let value = TABLE.iter().position(|&t| t == c)? as u32;
        acc = (acc << 6) | value;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Some(out)
}

/// L'origine du serveur, telle que `desk.json` la donne (`server` est une URL de page, pas une origine).
/// C'est elle qui nomme le compte du trousseau ET ce que `api_request` accepte de joindre.
pub fn origin_of(config: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let server = value.get("server")?.as_str()?;
    let url = url::Url::parse(server).ok()?;
    match url.scheme() {
        "http" | "https" => Some(url.origin().ascii_serialization()),
        _ => None,
    }
}

/// L'origine du service de connexion, quand `desk.json` en nomme un autre que le serveur (xauth peut vivre ailleurs).
pub fn login_origin(config: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let login = value.get("login")?.as_str()?;
    let url = url::Url::parse(login).ok()?;
    matches!(url.scheme(), "http" | "https").then(|| url.origin().ascii_serialization())
}

/// L'adresse de renouvellement, dérivée de celle de connexion : `…/login` -> `…/refresh`. La même règle que le Desk
/// (`lib/config.authUrl`) — une seule adresse configurée, les autres s'en déduisent, aucun second réglage à tenir d'accord.
pub fn refresh_url(config: &str) -> Option<String> {
    auth_url(config, "refresh")
}

/// L'adresse d'une étape d'authentification, dérivée de celle de CONNEXION (`…/login` -> `…/<action>`), exactement
/// comme la page la dérive (`lib/config.authUrl`) : une seule adresse configurée, pas une par étape à tenir d'accord.
pub fn auth_url(config: &str, action: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let login = value.get("login")?.as_str()?;
    login.strip_suffix("/login").map(|base| format!("{base}/{action}"))
}

/// L'adresse est-elle sur une origine permise ? Le JS le vérifie déjà (`desktop/transport.ts`) ; ici c'est le verrou.
/// Un jeton ne part QUE vers le serveur configuré : sans ce contrôle, une page compromise ferait poser l'en-tête
/// `Authorization` sur l'adresse de son choix — exactement ce que garder le jeton dans Rust devait empêcher.
pub fn allowed(raw: &str, origins: &[String]) -> Result<url::Url, String> {
    let url = url::Url::parse(raw).map_err(|_| format!("adresse refusée : « {raw} » n'est pas absolue"))?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err(format!("adresse refusée : le schéma « {} » n'est pas du réseau", url.scheme()));
    }
    let origin = url.origin().ascii_serialization();
    if origins.iter().any(|o| *o == origin) {
        Ok(url)
    } else {
        Err(format!("adresse refusée : {origin} n'est pas le serveur de cette application"))
    }
}

/// Ce que la PAGE a le droit de savoir de la session. Jamais un jeton : seulement ce qui s'affiche (le nom, l'organisation,
/// par les claims) et ce qui date (`exp`, pour savoir quand renouveler). Tout le reste reste dans le processus.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize)]
pub struct State {
    pub authenticated: bool,
    /// La charge utile du jeton d'accès, ou `null` : `sub`, `tenant_id`, `exp`… Rien de secret.
    pub claims: Option<serde_json::Value>,
    /// Les jetons survivront-ils à la fermeture ? Faux = repli mémoire (pas de trousseau sur cette machine), et le Desk le dit.
    pub persistent: bool,
    /// Le serveur a-t-il donné de quoi renouveler ? Un jeton de développement collé à la main n'en a pas.
    pub renewable: bool,
}

/// Ce qu'une connexion ou un renouvellement rend : `{access_token, refresh_token}`. On REFUSE une réponse 200 sans jeton
/// d'accès plutôt que d'ouvrir une session vide — c'est la forme qu'xauth donne à un mot de passe provisoire, et une
/// session sans jeton se traduirait par des 401 incompréhensibles à la première requête.
pub fn parse_tokens(body: &str) -> Result<Tokens, String> {
    let value: serde_json::Value = serde_json::from_str(body).map_err(|_| "réponse illisible du serveur d'authentification".to_string())?;
    let text = |key: &str| value.get(key).and_then(serde_json::Value::as_str).unwrap_or_default().to_string();
    let tokens = Tokens { access: text("access_token"), refresh: text("refresh_token") };
    tokens.check()?;
    Ok(tokens)
}

/// Retire d'un corps de réponse tout ce qui est un jeton, à quelque profondeur que ce soit. La page conduit le parcours
/// de connexion (organisation à choisir, double authentification, mot de passe provisoire) et a besoin du RESTE du
/// corps ; elle n'a besoin d'aucun jeton, et un seul oublié annulerait tout le bénéfice.
pub fn strip_tokens(value: &mut serde_json::Value) {
    const SECRETS: [&str; 4] = ["access_token", "refresh_token", "token", "id_token"];
    match value {
        serde_json::Value::Object(map) => {
            map.retain(|key, _| !SECRETS.contains(&key.as_str()));
            for (_, v) in map.iter_mut() {
                strip_tokens(v);
            }

        }
        serde_json::Value::Array(items) => items.iter_mut().for_each(strip_tokens),
        _ => {}
    }
}

/// Un échec, dit comme le SERVEUR le dit : un statut, un code reconnaissable et un message explicite.
///
/// Jamais une chaîne nue. Une commande qui rendait `Err("…")` faisait perdre à la page le statut et la structure : elle
/// aurait dû deviner d'après le texte. Avec cette forme, le Desk traite un refus du bureau exactement comme un refus du
/// web (`lib/api.normalizeError`), et l'utilisateur lit la raison du serveur plutôt qu'« une erreur est survenue ».
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub struct Failure {
    /// Le statut HTTP, ou **0** quand rien n'est parti (adresse refusée, réseau injoignable) : la page voit la différence.
    pub status: u16,
    pub code: String,
    pub message: String,
}

impl Failure {
    pub fn local(code: &str, message: impl Into<String>) -> Self {
        Self { status: 0, code: code.to_string(), message: message.into() }
    }

    /// L'échec que décrit une réponse du serveur. On lit les DEUX formes que le moteur produit : `{"detail":{"code","msg"}}`
    /// (l'API du DocType, xauth) et `{"error","message"}` (le contrôle de licence d'xlicense, sans `detail`). Un corps
    /// illisible n'invente rien : le statut parle, et le texte brut sert de message s'il est court.
    pub fn from_body(status: u16, body: &str) -> Self {
        let value: serde_json::Value = serde_json::from_str(body).unwrap_or(serde_json::Value::Null);
        let text = |v: &serde_json::Value, key: &str| v.get(key).and_then(serde_json::Value::as_str).map(str::to_string);
        if let Some(detail) = value.get("detail") {
            if let Some(message) = text(detail, "msg").or_else(|| text(detail, "message")) {
                return Self { status, code: text(detail, "code").unwrap_or_else(|| format!("http_{status}")), message };
            }
            if let Some(message) = detail.as_str() {
                return Self { status, code: format!("http_{status}"), message: message.to_string() };
            }
        }
        if let (Some(code), Some(message)) = (text(&value, "error"), text(&value, "message")) {
            return Self { status, code, message };
        }
        let fallback = body.trim();
        let message = if !fallback.is_empty() && fallback.len() <= 300 && value.is_null() {
            fallback.to_string()
        } else {
            format!("Le serveur a refusé la demande (statut {status})")
        };
        Self { status, code: format!("http_{status}"), message }
    }
}

/// Une faute LOCALE dont le message est déjà explicite (adresse refusée, corps illisible, réseau injoignable) : elle
/// devient un échec de statut 0, pour que la page n'ait jamais à lire une chaîne nue. Les échecs qui méritent un code
/// reconnaissable le posent eux-mêmes (`Failure::local("session_absent", …)`).
impl From<String> for Failure {
    fn from(message: String) -> Self {
        Self::local("desktop_refused", message)
    }
}

/// Ce qu'une réponse d'authentification laisse derrière elle quand la session n'est PAS encore ouverte : de quoi
/// franchir l'étape suivante. Gardé dans le processus, en mémoire seulement — un redémarrage redemande l'identité,
/// comme avant (la page le gardait dans un `ref`, perdu au rechargement).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Pending {
    /// Le jeton de renouvellement d'une connexion commencée : le serveur l'a émis, aucune organisation n'est choisie.
    pub refresh: String,
    /// Le défi de double authentification, en attente du code à six chiffres.
    pub mfa: String,
}

/// Ce qu'une réponse d'authentification signifie POUR LA SESSION. La page tranchait ainsi ; Rust tranche désormais
/// pareil, puisque c'est lui qui tient les jetons.
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    /// La session est ouverte : ces jetons sont les bons.
    Opened(Tokens),
    /// Une étape reste à franchir (organisation à choisir, double authentification) : rien n'est adopté.
    Waiting(Pending),
    /// Rien à garder : un refus, ou un mot de passe provisoire (dont le jeton n'est pas un jeton de session).
    Nothing,
}

/// L'issue d'une réponse d'xauth, jugée dans l'ORDRE où la page la jugeait — l'ordre compte :
///
/// - un mot de passe provisoire ne rend aucun jeton de session (jugé en premier, sans quoi une réponse sans jeton
///   passerait pour un refus et l'employé n'entrerait jamais) ;
/// - plusieurs organisations sans choix fait : le serveur a ouvert la session, mais elle n'est pas utilisable tant
///   qu'une organisation n'est pas choisie — on garde le jeton de renouvellement en attente ;
/// - double authentification : le défi attend un code ;
/// - sinon, les jetons rendus sont ceux de la session (un compte sans organisation en a un, valide et sans tenant).
pub fn outcome_of(body: &serde_json::Value) -> Outcome {
    let text = |key: &str| body.get(key).and_then(serde_json::Value::as_str).unwrap_or_default().to_string();
    let flag = |key: &str| body.get(key).and_then(serde_json::Value::as_bool).unwrap_or(false);
    if flag("password_change_required") {
        return Outcome::Nothing;
    }
    let choices = body.get("tenants").and_then(serde_json::Value::as_array).map(|t| !t.is_empty()).unwrap_or(false);
    if choices && text("tenant_id").is_empty() {
        return Outcome::Waiting(Pending { refresh: text("refresh_token"), mfa: String::new() });
    }
    if flag("mfa_required") {
        return Outcome::Waiting(Pending { refresh: text("refresh_token"), mfa: text("mfa_token") });
    }
    match (Tokens { access: text("access_token"), refresh: text("refresh_token") }) {
        t if t.check().is_ok() => Outcome::Opened(t),
        _ => Outcome::Nothing,
    }
}

/// La session du processus : le trousseau, et le verrou qui sérialise les renouvellements. Le jeton de renouvellement
/// d'xauth ne sert QU'UNE fois ; deux fenêtres qui l'échangeraient ensemble en perdraient une.
pub struct Session {
    secrets: Secrets,
    /// Ce qu'une connexion commencée a laissé : de quoi franchir l'étape suivante. En mémoire du processus seulement.
    pending: Mutex<Pending>,
    /// Le RETOUR d'un fournisseur d'identité, gardé sans être adopté. Un lien profond est une entrée non fiable :
    /// n'importe quel programme de la machine peut ouvrir `erp://oauth-callback?access_token=…`. On ne l'adopte donc
    /// qu'après que la fenêtre a reconnu SON nonce (`app_state`), et la page ne voit jamais les jetons qu'il porte.
    callback: Mutex<Option<serde_json::Value>>,
    /// Un seul renouvellement à la fois, pour tout le processus (toutes les fenêtres partagent la session).
    pub renewing: tokio::sync::Mutex<()>,
}

impl Session {
    pub fn new(secrets: Secrets) -> Self {
        Self { secrets, pending: Mutex::new(Pending::default()), callback: Mutex::new(None), renewing: tokio::sync::Mutex::new(()) }
    }

    /// Range ce qu'une réponse a laissé, et dit si la session est ouverte. Une étape franchie efface l'attente :
    /// un jeton d'étape ne sert qu'une fois, le garder n'ouvrirait que la porte à un rejeu.
    pub fn apply(&self, outcome: Outcome) -> Result<bool, String> {
        match outcome {
            Outcome::Opened(tokens) => {
                self.secrets.save(&tokens)?;
                *self.pending.lock().expect("attente") = Pending::default();
                Ok(true)
            }
            Outcome::Waiting(pending) => {
                *self.pending.lock().expect("attente") = pending;
                Ok(false)
            }
            Outcome::Nothing => {
                *self.pending.lock().expect("attente") = Pending::default();
                Ok(false)
            }
        }
    }

    /// Garde un retour OAuth sans l'adopter, et rend ce que la page a le droit d'en voir (sans aucun jeton).
    pub fn hold_callback(&self, query: serde_json::Value) -> serde_json::Value {
        let mut shown = query.clone();
        strip_tokens(&mut shown);
        *self.callback.lock().expect("retour") = Some(query);
        shown
    }

    /// Reprend le retour gardé — une seule fois : un retour rejoué ne doit pas rouvrir une session.
    pub fn take_callback(&self) -> Option<serde_json::Value> {
        self.callback.lock().expect("retour").take()
    }

    pub fn pending(&self) -> Pending {
        self.pending.lock().expect("attente").clone()
    }

    /// Le jeton de renouvellement à employer pour une étape : celui de l'attente, sinon celui de la session ouverte
    /// (changer d'organisation depuis une session déjà ouverte emprunte le même chemin).
    pub fn step_refresh(&self) -> Option<String> {
        let waiting = self.pending().refresh;
        if !waiting.is_empty() {
            return Some(waiting);
        }
        self.tokens().map(|t| t.refresh).filter(|r| !r.is_empty())
    }

    pub fn tokens(&self) -> Option<Tokens> {
        self.secrets.load()
    }

    pub fn adopt(&self, tokens: &Tokens) -> Result<State, String> {
        self.secrets.save(tokens)?;
        Ok(self.state())
    }

    pub fn forget(&self) {
        self.secrets.clear();
        *self.pending.lock().expect("attente") = Pending::default();
        *self.callback.lock().expect("retour") = None;
    }

    /// L'état tel que la page le verra. Un jeton illisible vaut « pas de session » : on ne prétend pas être connecté
    /// avec quelque chose qu'on ne sait pas lire.
    pub fn state(&self) -> State {
        match self.tokens() {
            Some(t) => {
                let claims = claims(&t.access);
                State {
                    authenticated: claims.is_some(),
                    claims,
                    persistent: self.secrets.available,
                    renewable: !t.refresh.is_empty(),
                }
            }
            None => State { persistent: self.secrets.available, ..State::default() },
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn memory() -> Secrets {
        Secrets::with_backend(Box::new(Memory::default()), "https://erp.example", false)
    }

    #[test]
    fn des_jetons_ecrits_se_relisent_et_la_deconnexion_les_efface() {
        let s = memory();
        assert_eq!(s.load(), None);
        let tokens = Tokens { access: "a.b.c".into(), refresh: "r".into() };
        s.save(&tokens).unwrap();
        assert_eq!(s.load(), Some(tokens));
        s.clear();
        assert_eq!(s.load(), None);
    }

    #[test]
    fn un_jeton_vide_ou_demesure_est_refuse() {
        let s = memory();
        assert!(s.save(&Tokens { access: String::new(), refresh: "r".into() }).is_err());
        let huge = "x".repeat(MAX_TOKEN + 1);
        assert!(s.save(&Tokens { access: huge.clone(), refresh: String::new() }).is_err());
        assert!(s.save(&Tokens { access: "a".into(), refresh: huge }).is_err());
        assert_eq!(s.load(), None, "rien de refusé ne doit avoir été écrit");
    }

    /// Le MÊME magasin partagé par plusieurs coffres : sans cela, le test ci-dessous ne prouverait rien.
    #[derive(Clone, Default)]
    struct Shared(std::sync::Arc<Memory>);

    impl Backend for Shared {
        fn read(&self, account: &str) -> Option<String> {
            self.0.read(account)
        }
        fn write(&self, account: &str, value: &str) -> Result<(), String> {
            self.0.write(account, value)
        }
        fn clear(&self, account: &str) {
            self.0.clear(account);
        }
    }

    #[test]
    fn deux_serveurs_sont_deux_sessions_dans_le_meme_trousseau() {
        // Un seul magasin, deux comptes : se connecter à la recette ne déconnecte pas de la production, et s'en
        // déconnecter ne touche pas l'autre. C'est tout l'objet du compte = origine du serveur.
        let shared = Shared::default();
        let prod = Secrets::with_backend(Box::new(shared.clone()), "https://prod", false);
        let recette = Secrets::with_backend(Box::new(shared.clone()), "https://recette", false);

        prod.save(&Tokens { access: "p.p.p".into(), refresh: "pr".into() }).unwrap();
        recette.save(&Tokens { access: "r.r.r".into(), refresh: "rr".into() }).unwrap();
        assert_eq!(prod.load().unwrap().access, "p.p.p");
        assert_eq!(recette.load().unwrap().access, "r.r.r");

        recette.clear();
        assert_eq!(recette.load(), None);
        assert_eq!(prod.load().unwrap().access, "p.p.p", "la production doit être intacte");
    }

    #[test]
    fn les_claims_d_un_jwt_se_lisent_sans_en_verifier_la_signature() {
        // {"sub":"alice","tenant_id":"acme","exp":1800000000} en base64url, sans remplissage.
        let payload = "eyJzdWIiOiJhbGljZSIsInRlbmFudF9pZCI6ImFjbWUiLCJleHAiOjE4MDAwMDAwMDB9";
        let token = format!("entete.{payload}.signature");
        let c = claims(&token).expect("claims lisibles");
        assert_eq!(c["sub"], "alice");
        assert_eq!(c["tenant_id"], "acme");
        assert_eq!(c["exp"], 1_800_000_000_i64);
    }

    #[test]
    fn un_jeton_illisible_ne_rend_rien_plutot_que_de_paniquer() {
        for bad in ["", "un.deux", "a.!!!.c", "a.bm90IGpzb24.c"] {
            assert_eq!(claims(bad), None, "{bad}");
        }
    }
}

#[cfg(test)]
mod etat_et_reponses {
    use super::*;

    /// Un JWT dont seule la charge utile compte (la signature n'est jamais vérifiée ici : le serveur est l'autorité).
    fn jwt(payload: &str) -> String {
        const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        let mut out = String::new();
        let bytes = payload.as_bytes();
        for chunk in bytes.chunks(3) {
            let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
            let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
            for i in 0..chunk.len() + 1 {
                out.push(TABLE[((n >> (18 - 6 * i)) & 63) as usize] as char);
            }
        }
        format!("entete.{out}.signature")
    }

    fn session() -> Session {
        Session::new(Secrets::with_backend(Box::new(Memory::default()), "https://erp.example", true))
    }

    #[test]
    fn la_page_recoit_les_claims_jamais_le_jeton() {
        let s = session();
        let access = jwt(r#"{"sub":"alice","tenant_id":"acme","exp":1}"#);
        let state = s.adopt(&Tokens { access: access.clone(), refresh: "r1".into() }).expect("adoption");
        assert!(state.authenticated && state.renewable && state.persistent);
        assert_eq!(state.claims.as_ref().and_then(|c| c["sub"].as_str()), Some("alice"));
        // Rien de ce qui part vers la page ne contient le jeton.
        let rendu = serde_json::to_string(&state).expect("sérialisation");
        assert!(!rendu.contains(&access) && !rendu.contains("r1"), "un jeton a fuité vers la page : {rendu}");
    }

    #[test]
    fn sans_session_rien_n_est_authentifie_et_le_repli_est_annonce() {
        let memoire = Session::new(Secrets::with_backend(Box::new(Memory::default()), "https://erp.example", false));
        let state = memoire.state();
        assert!(!state.authenticated && state.claims.is_none() && !state.renewable);
        assert!(!state.persistent, "sans trousseau, la page doit savoir que la session partira à la fermeture");
    }

    #[test]
    fn un_jeton_illisible_ne_fait_pas_une_session() {
        let s = session();
        s.adopt(&Tokens { access: "pas-un-jwt".into(), refresh: String::new() }).expect("adoption");
        let state = s.state();
        assert!(!state.authenticated, "on ne se dit pas connecté avec un jeton qu'on ne sait pas lire");
        assert!(!state.renewable);
    }

    #[test]
    fn oublier_la_session_la_retire_du_trousseau() {
        let s = session();
        s.adopt(&Tokens { access: jwt(r#"{"sub":"a"}"#), refresh: "r".into() }).expect("adoption");
        s.forget();
        assert!(s.tokens().is_none() && !s.state().authenticated);
    }

    #[test]
    fn une_reponse_d_authentification_se_lit_et_le_renouvellement_est_facultatif() {
        let t = parse_tokens(r#"{"access_token":"a1","refresh_token":"r1","token_type":"bearer"}"#).expect("lecture");
        assert_eq!((t.access.as_str(), t.refresh.as_str()), ("a1", "r1"));
        // Un jeton collé à la main ne se renouvelle pas : c'est permis, et `renewable` le dira.
        assert_eq!(parse_tokens(r#"{"access_token":"a1"}"#).expect("lecture").refresh, "");
    }

    #[test]
    fn une_reponse_sans_jeton_est_refusee_plutot_qu_une_session_vide() {
        // La forme qu'xauth donne à un mot de passe provisoire : 200, mais aucun jeton.
        let refus = parse_tokens(r#"{"password_change_required":true,"password_change_token":"t"}"#);
        assert!(refus.is_err(), "une réponse sans jeton d'accès ne doit pas ouvrir de session");
        assert!(parse_tokens("pas du json").is_err());
    }
}

#[cfg(test)]
mod origines {
    use super::*;

    #[test]
    fn l_origine_vient_du_serveur_de_desk_json() {
        assert_eq!(origin_of(r#"{"server":"https://erp.example/app/xcore-doctype/desk/"}"#).as_deref(), Some("https://erp.example"));
        assert_eq!(origin_of(r#"{"server":"http://127.0.0.1:8000/app/x/desk/"}"#).as_deref(), Some("http://127.0.0.1:8000"));
        for mauvais in [r#"{"server":"file:///x"}"#, r#"{"server":"pas une url"}"#, "{}", "pas du json"] {
            assert!(origin_of(mauvais).is_none(), "{mauvais}");
        }
    }

    #[test]
    fn le_jeton_ne_part_que_vers_le_serveur_configure() {
        let permis = vec!["https://erp.example".to_string(), "https://auth.example".to_string()];
        assert!(allowed("https://erp.example/app/doc/Invoice", &permis).is_ok());
        assert!(allowed("https://auth.example/login", &permis).is_ok());
        // Une page compromise ne fait pas poser l'en-tête ailleurs.
        for refuse in ["https://voleur.example/collecte", "https://erp.example.voleur.test/x", "http://erp.example/x", "file:///etc/passwd", "/relatif"] {
            assert!(allowed(refuse, &permis).is_err(), "{refuse} aurait dû être refusée");
        }
    }
}

#[cfg(test)]
mod adresses {
    use super::*;

    const CONFIG: &str = r#"{"server":"https://erp.example/app/x/desk/","login":"https://auth.example/app/auth/login"}"#;

    #[test]
    fn le_service_de_connexion_peut_vivre_ailleurs_que_le_serveur() {
        assert_eq!(login_origin(CONFIG).as_deref(), Some("https://auth.example"));
        assert_eq!(origin_of(CONFIG).as_deref(), Some("https://erp.example"));
        // Sans `login`, rien n'est deviné : le Desk collera un jeton à la main.
        assert!(login_origin(r#"{"server":"https://erp.example/"}"#).is_none());
    }

    #[test]
    fn l_adresse_de_renouvellement_se_deduit_de_celle_de_connexion() {
        assert_eq!(refresh_url(CONFIG).as_deref(), Some("https://auth.example/app/auth/refresh"));
        // Une adresse qui n'a pas cette forme ne donne rien : on ne fabrique pas une adresse au hasard.
        assert!(refresh_url(r#"{"login":"https://auth.example/entrer"}"#).is_none());
        assert!(refresh_url("{}").is_none());
    }
}

#[cfg(test)]
mod corps_sans_jetons {
    use super::*;

    #[test]
    fn le_parcours_reste_lisible_mais_aucun_jeton_ne_repart() {
        let mut body: serde_json::Value = serde_json::from_str(
            r#"{"access_token":"a","refresh_token":"r","onboarding_required":true,
                 "user":{"email":"alice@example.fr","token":"interne"},
                 "tenants":[{"id":"acme","access_token":"encore"}]}"#,
        )
        .expect("json");
        strip_tokens(&mut body);
        let rendu = serde_json::to_string(&body).expect("sérialisation");
        for secret in ["\"a\"", "\"r\"", "interne", "encore"] {
            assert!(!rendu.contains(secret), "un jeton a fuité : {rendu}");
        }
        // Ce dont la page a besoin pour conduire la suite est intact.
        assert_eq!(body["onboarding_required"], serde_json::json!(true));
        assert_eq!(body["user"]["email"], serde_json::json!("alice@example.fr"));
        assert_eq!(body["tenants"][0]["id"], serde_json::json!("acme"));
    }
}

#[cfg(test)]
mod echecs_uniformes {
    use super::*;

    #[test]
    fn la_raison_du_serveur_passe_telle_quelle() {
        // La forme du moteur et d'xauth.
        let f = Failure::from_body(422, r#"{"detail":{"code":"link_not_found","msg":"Article introuvable : 'X'"}}"#);
        assert_eq!((f.status, f.code.as_str(), f.message.as_str()), (422, "link_not_found", "Article introuvable : 'X'"));
        // Celle du contrôle de licence d'xlicense, sans `detail`.
        let g = Failure::from_body(402, r#"{"error":"module_not_in_plan","message":"Le module « crm » n’est pas inclus."}"#);
        assert_eq!((g.code.as_str(), g.message.as_str()), ("module_not_in_plan", "Le module « crm » n’est pas inclus."));
        // `detail` en simple chaîne (FastAPI par défaut).
        assert_eq!(Failure::from_body(404, r#"{"detail":"Introuvable"}"#).message, "Introuvable");
    }

    #[test]
    fn un_corps_illisible_n_invente_pas_de_code_mais_dit_le_statut() {
        let f = Failure::from_body(500, "<html>Bad Gateway</html>");
        assert_eq!(f.code, "http_500");
        assert_eq!(f.message, "<html>Bad Gateway</html>", "un texte court renseigne plus que « erreur 500 »");
        let vide = Failure::from_body(503, "");
        assert_eq!(vide.message, "Le serveur a refusé la demande (statut 503)");
        // Un corps JSON sans forme connue ne doit pas être recraché brut (il peut être long et illisible).
        assert_eq!(Failure::from_body(500, r#"{"quelque":"chose"}"#).message, "Le serveur a refusé la demande (statut 500)");
    }

    #[test]
    fn un_echec_local_se_distingue_par_un_statut_nul() {
        let f = Failure::local("network_refused", "Adresse refusée : « https://ailleurs.example » n'est pas le serveur configuré");
        assert_eq!(f.status, 0, "rien n'est parti : la page doit pouvoir le distinguer d'un refus du serveur");
        assert!(f.message.contains("ailleurs.example"));
    }
}

#[cfg(test)]
mod issues_d_authentification {
    use super::*;

    fn outcome(raw: &str) -> Outcome {
        outcome_of(&serde_json::from_str(raw).expect("json"))
    }

    #[test]
    fn une_session_ouverte_rend_ses_jetons() {
        assert_eq!(
            outcome(r#"{"access_token":"a","refresh_token":"r","tenant_id":"acme"}"#),
            Outcome::Opened(Tokens { access: "a".into(), refresh: "r".into() })
        );
        // Un compte SANS organisation : le jeton est valide (sans tenant) et sert à en créer ou en rejoindre une.
        assert_eq!(
            outcome(r#"{"access_token":"a","refresh_token":"r","onboarding_required":true}"#),
            Outcome::Opened(Tokens { access: "a".into(), refresh: "r".into() })
        );
    }

    #[test]
    fn plusieurs_organisations_laissent_la_session_fermee_mais_gardent_de_quoi_choisir() {
        let out = outcome(r#"{"access_token":"a","refresh_token":"r","tenants":[{"id":"acme"},{"id":"globex"}]}"#);
        assert_eq!(out, Outcome::Waiting(Pending { refresh: "r".into(), mfa: String::new() }));
        // Une organisation DÉJÀ choisie n'est plus une étape.
        assert!(matches!(outcome(r#"{"access_token":"a","refresh_token":"r","tenant_id":"acme","tenants":[{"id":"acme"}]}"#), Outcome::Opened(_)));
    }

    #[test]
    fn la_double_authentification_garde_son_defi() {
        assert_eq!(
            outcome(r#"{"mfa_required":true,"mfa_token":"m1"}"#),
            Outcome::Waiting(Pending { refresh: String::new(), mfa: "m1".into() })
        );
    }

    #[test]
    fn un_mot_de_passe_provisoire_n_ouvre_rien_et_se_juge_en_premier() {
        // Jugé AVANT le reste : sans cela, une réponse 200 sans jeton passerait pour un refus.
        assert_eq!(outcome(r#"{"password_change_required":true,"password_change_token":"t"}"#), Outcome::Nothing);
        assert_eq!(outcome(r#"{}"#), Outcome::Nothing);
    }
}

#[cfg(test)]
mod attente_entre_deux_etapes {
    use super::*;

    fn session() -> Session {
        Session::new(Secrets::with_backend(Box::new(Memory::default()), "https://erp.example", true))
    }

    #[test]
    fn une_etape_garde_de_quoi_la_franchir_sans_ouvrir_de_session() {
        let s = session();
        let ouverte = s.apply(Outcome::Waiting(Pending { refresh: "r1".into(), mfa: String::new() })).expect("attente");
        assert!(!ouverte && !s.state().authenticated, "aucune organisation choisie : rien n'est ouvert");
        assert_eq!(s.step_refresh().as_deref(), Some("r1"));
    }

    #[test]
    fn franchir_l_etape_ouvre_la_session_et_efface_l_attente() {
        let s = session();
        s.apply(Outcome::Waiting(Pending { refresh: "r1".into(), mfa: "m".into() })).expect("attente");
        s.apply(Outcome::Opened(Tokens { access: "a".into(), refresh: "r2".into() })).expect("ouverture");
        assert_eq!(s.pending(), Pending::default(), "un jeton d'étape ne sert qu'une fois");
        assert_eq!(s.step_refresh().as_deref(), Some("r2"), "ensuite, c'est celui de la session");
    }

    #[test]
    fn un_refus_n_abandonne_pas_une_attente_qui_n_existe_plus() {
        let s = session();
        s.apply(Outcome::Waiting(Pending { refresh: "r1".into(), mfa: String::new() })).expect("attente");
        s.apply(Outcome::Nothing).expect("refus");
        assert_eq!(s.pending(), Pending::default());
        assert!(s.step_refresh().is_none());
    }

    #[test]
    fn la_deconnexion_efface_aussi_ce_qui_attendait() {
        let s = session();
        s.apply(Outcome::Opened(Tokens { access: "a".into(), refresh: "r".into() })).expect("ouverture");
        s.apply(Outcome::Waiting(Pending { refresh: "autre".into(), mfa: String::new() })).expect("attente");
        s.forget();
        assert!(s.step_refresh().is_none() && s.tokens().is_none());
    }
}

#[cfg(test)]
mod retour_oauth {
    use super::*;

    fn session() -> Session {
        Session::new(Secrets::with_backend(Box::new(Memory::default()), "https://erp.example", true))
    }

    #[test]
    fn le_retour_est_garde_sans_etre_adopte_et_la_page_n_en_voit_aucun_jeton() {
        let s = session();
        let query = serde_json::json!({ "access_token": "a", "refresh_token": "r", "app_state": "nonce-1", "tenant_id": "acme" });
        let shown = s.hold_callback(query);
        // Rien n'est ouvert : la fenêtre n'a pas encore reconnu son nonce.
        assert!(!s.state().authenticated, "un lien profond ne doit pas ouvrir une session à lui seul");
        let rendu = serde_json::to_string(&shown).expect("sérialisation");
        assert!(!rendu.contains("\"a\"") && !rendu.contains("\"r\""), "un jeton a fuité vers la page : {rendu}");
        // Ce qu'il faut pour reconnaître le retour est là.
        assert_eq!(shown["app_state"], serde_json::json!("nonce-1"));
        assert_eq!(shown["tenant_id"], serde_json::json!("acme"));
    }

    #[test]
    fn le_retour_ne_se_reprend_qu_une_fois() {
        let s = session();
        s.hold_callback(serde_json::json!({ "access_token": "a", "app_state": "n" }));
        assert!(s.take_callback().is_some());
        assert!(s.take_callback().is_none(), "un retour rejoué ne doit pas rouvrir une session");
    }

    #[test]
    fn un_second_retour_remplace_le_premier() {
        let s = session();
        s.hold_callback(serde_json::json!({ "access_token": "a1", "app_state": "n1" }));
        s.hold_callback(serde_json::json!({ "access_token": "a2", "app_state": "n2" }));
        let held = s.take_callback().expect("retour");
        assert_eq!(held["app_state"], serde_json::json!("n2"));
    }

    #[test]
    fn la_deconnexion_jette_un_retour_en_attente() {
        let s = session();
        s.hold_callback(serde_json::json!({ "access_token": "a", "app_state": "n" }));
        s.forget();
        assert!(s.take_callback().is_none());
    }
}
