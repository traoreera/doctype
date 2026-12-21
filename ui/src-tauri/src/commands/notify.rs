//! Notification native du système, avec dédoublonnage entre fenêtres.
//!
//! La même nouvelle est apprise par TOUTES les fenêtres en même temps (`bell.changed` sur xpulse, ou la
//! relecture de la cloche) : une seule notification à l'écran suffit, et c'est le processus qui tranche —
//! les fenêtres ne se connaissent pas entre elles. Une clé déjà montrée dans `DEDUP` est ignorée ; passée,
//! elle repasse (un second événement pour le même document est une vraie nouvelle).

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_notification::NotificationExt;

/// Fenêtre de dédoublonnage : les fenêtres apprennent la nouvelle à quelques millisecondes d'écart.
const DEDUP: Duration = Duration::from_secs(120);
const MAX_SEEN: usize = 512;
const TITLE_MAX: usize = 200;
const BODY_MAX: usize = 2000;

#[derive(Default)]
pub(crate) struct Notifier {
    seen: Mutex<HashMap<String, Instant>>,
}

impl Notifier {
    /// `true` quand la clé n'a pas été notifiée récemment — et la retient. Testable sans Tauri.
    fn fresh(&self, key: &str, now: Instant) -> bool {
        let mut seen = self.seen.lock().expect("notifications");
        seen.retain(|_, at| now.saturating_duration_since(*at) < DEDUP);
        if seen.len() >= MAX_SEEN {
            seen.clear();
        }
        // Une clé déjà fraîche est refusée SANS rafraîchir son échéance : sinon des fenêtres qui relisent en boucle
        // la garderait étouffée indéfiniment, et une vraie nouvelle pour elle ne passerait jamais.
        if seen.contains_key(key) {
            return false;
        }
        seen.insert(key.to_string(), now);
        true
    }
}

/// `true` : montrée ; `false` : déjà montrée récemment (une autre fenêtre est passée la première).
#[tauri::command]
pub(crate) fn notify_os(
    app: AppHandle,
    title: String,
    body: String,
    key: String,
    link: Option<String>,
) -> Result<bool, String> {
    let notifier = app.state::<Notifier>();
    if !notifier.fresh(&key, Instant::now()) {
        return Ok(false);
    }
    let title: String = title.chars().take(TITLE_MAX).collect();
    let body: String = body.chars().take(BODY_MAX).collect();
    if title.trim().is_empty() {
        return Ok(false);
    }
    let mut builder = app.notification().builder().title(title).body(body);
    // Le clic y retrouvera la route du Desk (`#/…`) ou la page externe à ouvrir : la plateforme le lui rend.
    if let Some(link) = link.filter(|l| openable_link(l)) {
        builder = builder.extra("link", link);
    }
    builder
        .show()
        .map_err(|e| format!("notification refusée par le système : {e}"))?;
    Ok(true)
}

/// Ce qu'un clic peut rouvrir : une route du Desk ou une page https — rien d'autre ne mérite d'être suivi.
fn openable_link(link: &str) -> bool {
    let link = link.trim();
    (link.starts_with("#/") && link.len() <= 500) || (link.starts_with("https://") && link.len() <= 1000)
}

/// Un clic (`tap`) sur une notification : la fenêtre principale revient au premier plan et la page y est dite
/// quoi ouvrir (`desk:notification-open`, que `desktop/main.ts` traduit en route ou en page externe).
pub(crate) fn watch_clicks<R: tauri::Runtime>(app: &tauri::App<R>) {
    use tauri_plugin_notification::NotificationExt;
    let handle = app.handle().clone();
    // Le `clone` est requis : `notification()` rend une référence qui emprunte le handle, et celui-ci part dans la fermeture.
    let _ = handle.clone().notification().on_action(move |performed| {
        if performed.action_id() != "tap" {
            return;
        }
        crate::app::focus_main(&handle);
        let Some(window) = handle.get_webview_window("main") else {
            return;
        };
        let link = performed
            .notification()
            .and_then(|n| n.extra().get("link"))
            .and_then(|v| v.as_str())
            .filter(|l| openable_link(l))
            .map(str::to_string);
        if let Some(link) = link {
            let _ = window.emit("desk:notification-open", link);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn une_cle_recentne_se_repete_pas_avant_dedup() {
        let n = Notifier::default();
        let t0 = Instant::now();
        assert!(n.fresh("a", t0));
        assert!(!n.fresh("a", t0 + Duration::from_secs(5)));
        assert!(n.fresh("b", t0 + Duration::from_secs(5)));
        assert!(n.fresh("a", t0 + DEDUP + Duration::from_secs(1)), "passé le délai, la même clé repasse");
    }

    #[test]
    fn seuls_les_liens_ouvrables_passent() {
        assert!(openable_link("#/Sales%20Invoice/FA-0001"));
        assert!(openable_link("https://exemple.fr/vers/la-page"));
        assert!(!openable_link("file:///etc/passwd"));
        assert!(!openable_link("javascript:alert(1)"));
        assert!(!openable_link("erp://oauth-callback"));
        assert!(openable_link("#/"));
    }

    #[test]
    fn le_registre_reste_borne() {
        let n = Notifier::default();
        let t0 = Instant::now();
        for i in 0..MAX_SEEN {
            assert!(n.fresh(&format!("k{i}"), t0));
        }
        assert!(n.fresh("de-trop", t0), "au-delà du plafond le registre repart à zéro");
    }
}
