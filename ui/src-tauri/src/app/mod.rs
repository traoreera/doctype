//! Assemblage Tauri : plugins, commandes et cycle de vie du processus.

mod state;

pub(crate) use state::Desktop;

use std::sync::atomic::{AtomicBool, Ordering};

use tauri::{Emitter, Manager, Runtime};

use crate::commands;
use crate::commands::notify::Notifier;
use crate::policy;
use crate::vault::Vault;

/// `true` quand l'icône de barre système a pu être posée : seule alors la fermeture de la fenêtre principale
/// la met dans la boîte au lieu de quitter. Sans elle, fermer reste fermer.
static HAS_TRAY: AtomicBool = AtomicBool::new(false);

/// Ramène la fenêtre principale au premier plan : dé-minimisée, montrée (elle peut être MASQUÉE dans la
/// boîte), focalisée. Partagée par le second lancement, le menu de la barre et le clic sur une notification.
pub(crate) fn focus_main<R: Runtime>(app: &tauri::AppHandle<R>) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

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

/// L'icône de la barre système : le Desk reste à portée quand sa fenêtre est masquée. Deux gestes : rouvrir, quitter.
/// `false` si le système refuse (pas d'appindicator, par exemple) — l'appelant garde alors la fermeture ordinaire.
fn build_tray(app: &tauri::App) -> bool {
    use tauri::menu::{Menu, MenuItem};
    use tauri::tray::TrayIconBuilder;
    let built = (|| -> tauri::Result<bool> {
        let show = MenuItem::with_id(app, "desk-show", "Ouvrir le Desk", true, None::<&str>)?;
        let quit = MenuItem::with_id(app, "desk-quit", "Quitter", true, None::<&str>)?;
        let menu = Menu::with_items(app, &[&show, &quit])?;
        let Some(icon) = app.default_window_icon().cloned() else {
            eprintln!("[desk] pas d'icône du bundle : la barre système est ignorée");
            return Ok(false);
        };
        TrayIconBuilder::new()
            .icon(icon)
            .menu(&menu)
            .tooltip("Desk")
            .on_menu_event(|app, event| match event.id.as_ref() {
                "desk-show" => focus_main(app),
                "desk-quit" => app.exit(0),
                _ => {}
            })
            .build(app)?;
        Ok(true)
    })();
    match built {
        Ok(ok) => ok,
        Err(e) => {
            eprintln!("[desk] barre système indisponible : {e}");
            false
        }
    }
}

pub(crate) fn run() {
    let mut builder = tauri::Builder::default();
    #[cfg(desktop)]
    {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            focus_main(app);
        }));
    }
    builder
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            None,
        ))
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_http::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(navigation_guard())
        .manage(Vault::default())
        .manage(Notifier::default())
        .invoke_handler(tauri::generate_handler![
            commands::desktop::desk_config,
            commands::vault::vault_all,
            commands::vault::vault_set,
            commands::vault::vault_lock,
            commands::vault::vault_unlock,
            commands::desktop::open_external,
            commands::desktop::save_file,
            commands::desktop::open_window,
            commands::desktop::autostart_set,
            commands::notify::notify_os,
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
            crate::windowstate::restore(app);
            commands::notify::watch_clicks(app);
            HAS_TRAY.store(build_tray(app), Ordering::Relaxed);
            Ok(())
        })
        .on_window_event(|window, event| {
            // Fermer la fenêtre principale la MET DANS LA BOÎTE (barre système) au lieu de quitter : la session et les
            // autres fenêtres restent. « Quitter » du menu de la barre termine vraiment l'application. Sans barre
            // système, la fermeture reste une fermeture.
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" && HAS_TRAY.load(Ordering::Relaxed) {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
            if matches!(event, tauri::WindowEvent::Destroyed) {
                window.state::<Vault>().release(window.label());
            }
            crate::windowstate::track(window, event);
        })
        .run(tauri::generate_context!())
        .expect("le Desk n'a pas pu démarrer");
}
