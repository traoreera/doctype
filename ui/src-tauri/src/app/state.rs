//! État partagé du processus de bureau.

use crate::session;

/// Session et destinations réseau autorisées pour toute l'application et ses fenêtres.
pub(crate) struct Desktop {
    pub(crate) session: session::Session,
    pub(crate) origins: Vec<String>,
    pub(crate) refresh_url: Option<String>,
    pub(crate) config: String,
}

impl Desktop {
    pub(crate) fn auth_url(&self, action: &str) -> Option<String> {
        session::auth_url(&self.config, action)
    }

    pub(crate) fn load(app: &tauri::AppHandle) -> Self {
        let config = crate::commands::desktop::desk_config(app.clone()).unwrap_or_default();
        let origin = session::origin_of(&config);
        let login = session::login_origin(&config);
        let mut origins: Vec<String> = origin.iter().cloned().collect();
        if let Some(extra) = login.filter(|o| Some(o) != origin.as_ref()) {
            origins.push(extra);
        }
        let account = origin.unwrap_or_else(|| "xcore-doctype-desk".into());
        let secrets = session::Secrets::open(&account);
        if !secrets.available {
            eprintln!("[desk] aucun trousseau sur cette machine : la session restera en mémoire et partira à la fermeture");
        }
        Self {
            session: session::Session::new(secrets),
            origins,
            refresh_url: session::refresh_url(&config),
            config,
        }
    }
}
