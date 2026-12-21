use std::sync::atomic::{AtomicUsize, Ordering};

use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

use crate::policy;

const BUNDLED_CONFIG: &str = include_str!("../../desk.json");
static WINDOWS: AtomicUsize = AtomicUsize::new(2);

/// Lit `desk.json` depuis le chemin configuré, le dossier utilisateur ou la configuration embarquée.
#[tauri::command]
pub(crate) fn desk_config(app: AppHandle) -> Result<String, String> {
    if let Some(path) = std::env::var_os("XDESK_CONFIG").filter(|p| !p.is_empty()) {
        return std::fs::read_to_string(&path).map_err(|e| {
            format!(
                "XDESK_CONFIG : {} illisible ({e})",
                std::path::Path::new(&path).display()
            )
        });
    }
    if let Ok(dir) = app.path().app_config_dir() {
        let path = dir.join("desk.json");
        if path.exists() {
            return std::fs::read_to_string(&path)
                .map_err(|e| format!("{} illisible ({e})", path.display()));
        }
    }
    Ok(BUNDLED_CONFIG.to_string())
}

#[tauri::command]
pub(crate) fn open_external(app: AppHandle, url: String) -> Result<(), String> {
    use tauri_plugin_opener::OpenerExt;
    let url = policy::external(&url)?;
    app.opener()
        .open_url(url.as_str(), None::<&str>)
        .map_err(|e| format!("ouverture refusée par le système : {e}"))
}

/// `true` : enregistré ; `false` : dialogue refermé. `open` : le fichier est ensuite ouvert par le système
/// (impression : le PDF part dans le lecteur, qui sait imprimer — la WebView, elle, ne sait pas).
#[tauri::command]
pub(crate) async fn save_file(
    app: AppHandle,
    filename: String,
    bytes: Vec<u8>,
    open: Option<bool>,
) -> Result<bool, String> {
    use tauri_plugin_dialog::DialogExt;
    // Le dialogue est à rappel, pas à `await` : on lui passe un canal et on attend son choix sans bloquer la boucle.
    let (tx, rx) = tokio::sync::oneshot::channel();
    app.dialog()
        .file()
        .set_file_name(policy::filename(&filename))
        .save_file(move |picked| {
            let _ = tx.send(picked);
        });
    let Some(picked) = rx
        .await
        .map_err(|_| "dialogue d'enregistrement interrompu".to_string())?
    else {
        return Ok(false);
    };
    let path = picked
        .into_path()
        .map_err(|e| format!("emplacement inutilisable : {e}"))?;
    std::fs::write(&path, bytes)
        .map_err(|e| format!("écriture impossible dans {} : {e}", path.display()))?;
    if open.unwrap_or(false) {
        use tauri_plugin_opener::OpenerExt;
        // Le fichier EST enregistré : un lecteur absent ne doit pas faire croire que l'enregistrement a échoué.
        if let Err(e) = app.opener().open_path(path.display().to_string(), None::<&str>) {
            eprintln!("[desk] fichier enregistré mais non ouvert par le système : {e}");
        }
    }
    Ok(true)
}

/// « autostart » de `desk.json` : `true` inscrit l'application au démarrage de la session, `false` la retire.
/// La page n'appelle cela qu'aux lancements où la clé est présente — absent, on ne touche à rien.
#[tauri::command]
pub(crate) fn autostart_set(app: AppHandle, enabled: bool) -> Result<(), String> {
    use tauri_plugin_autostart::ManagerExt;
    let result = if enabled {
        app.autolaunch().enable()
    } else {
        app.autolaunch().disable()
    };
    result.map_err(|e| format!("démarrage automatique non réglé : {e}"))
}

/// Ouvre une autre fenêtre du Desk sur une route interne validée.
#[tauri::command]
pub(crate) async fn open_window(app: AppHandle, route: String) -> Result<(), String> {
    let route = policy::route(&route)?;
    let label = format!("desk-{}", WINDOWS.fetch_add(1, Ordering::Relaxed));
    WebviewWindowBuilder::new(
        &app,
        label,
        WebviewUrl::App(format!("index.html#{route}").into()),
    )
    .title("Desk")
    .inner_size(1280.0, 800.0)
    .min_inner_size(380.0, 500.0)
    // Comme la fenêtre principale : le temps réel (SSE xpulse) ne doit pas se mettre en pause quand la fenêtre est cachée.
    .background_throttling(tauri::utils::config::BackgroundThrottlingPolicy::Disabled)
    .build()
    .map(|_| ())
    .map_err(|e| format!("fenêtre non ouverte : {e}"))
}
