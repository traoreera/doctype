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

/// `true` : enregistré ; `false` : dialogue refermé.
#[tauri::command]
pub(crate) async fn save_file(
    app: AppHandle,
    filename: String,
    bytes: Vec<u8>,
) -> Result<bool, String> {
    use tauri_plugin_dialog::DialogExt;
    let Some(picked) = app
        .dialog()
        .file()
        .set_file_name(policy::filename(&filename))
        .blocking_save_file()
    else {
        return Ok(false);
    };
    let path = picked
        .into_path()
        .map_err(|e| format!("emplacement inutilisable : {e}"))?;
    std::fs::write(&path, bytes)
        .map_err(|e| format!("écriture impossible dans {} : {e}", path.display()))?;
    Ok(true)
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
    .build()
    .map(|_| ())
    .map_err(|e| format!("fenêtre non ouverte : {e}"))
}
