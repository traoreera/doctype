//! Assemblage Tauri : plugins, commandes et cycle de vie du processus.

mod state;

pub(crate) use state::Desktop;

use tauri::{Emitter, Manager, Runtime};

use crate::commands;
use crate::policy;
use crate::vault::Vault;

/// Le verrou des navigations : quoi que fasse la page, la WebView ne charge que l'application.
fn navigation_guard<R: Runtime>() -> tauri::plugin::TauriPlugin<R> {
    tauri::plugin::Builder::new("desk-navigation")
        .on_navigation(|webview, url| {
            let dev = if tauri::is_dev() {
                webview.config().build.dev_url.clone()
            } else {
                None
            };
            let allowed = policy::internal(url, dev.as_ref());
            if !allowed {
                eprintln!(
                    "[desk] navigation refusée : {}",
                    policy::destination_hint(url)
                );
            }
            allowed
        })
        .build()
}

pub(crate) fn run() {
    let mut builder = tauri::Builder::default();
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
            commands::desktop::desk_config,
            commands::vault::vault_all,
            commands::vault::vault_set,
            commands::vault::vault_lock,
            commands::vault::vault_unlock,
            commands::desktop::open_external,
            commands::desktop::save_file,
            commands::desktop::open_window,
            commands::api::api_request,
            commands::auth::auth_exchange,
            commands::auth::auth_select_tenant,
            commands::auth::auth_verify_mfa,
            commands::auth::auth_setup,
            commands::auth::auth_adopt_callback,
            commands::auth::session_refresh,
            commands::auth::session_state,
            commands::auth::session_forget
        ])
        .setup(|app| {
            #[cfg(any(target_os = "linux", all(debug_assertions, windows)))]
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                if let Err(e) = app.deep_link().register_all() {
                    eprintln!("[desk] schéma erp:// non inscrit auprès du système : {e}");
                }
            }
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                let handle = app.handle().clone();
                app.deep_link().on_open_url(move |event| {
                    for raw in event.urls() {
                        let shown = match commands::auth::oauth_query(raw.as_str()) {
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
            app.manage(Desktop::load(app.handle()));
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
