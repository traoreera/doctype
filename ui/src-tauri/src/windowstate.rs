//! Géométrie de la fenêtre principale : taille, position et état maximisé, mémorisés dans le dossier de
//! configuration de l'application (`window.json`) et restaurés au lancement. Les fenêtres `desk-N` (documents
//! secondaires) ne sont pas suivies : elles s'ouvrent toujours à la taille par défaut.
//!
//! L'écriture est DIFFÉRÉE : un redimensionnement ou un déplacement émet des événements en rafale, on n'écrit
//! qu'une fois le geste terminé (~400 ms de silence). Une écriture atomique (fichier temporaire + renommage)
//! évite qu'un arrêt en pleine écriture laisse un JSON tronqué.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, LogicalPosition, LogicalSize, Manager, Size, Window, WindowEvent};

const FILE: &str = "window.json";
/// Garde-fou contre les valeurs absurdes (écran débranché, fichier édité à la main) : en dehors, on ignore tout.
const MIN_SIZE: f64 = 200.0;
const MAX_SIZE: f64 = 16384.0;
const MAX_OFFSET: f64 = 65536.0;

#[derive(Debug, Serialize, Deserialize)]
struct Geometry {
    width: f64,
    height: f64,
    x: f64,
    y: f64,
    maximized: bool,
}

impl Geometry {
    /// Des valeurs hors bornes (fichier édité à la main, NaN d'un plantage) ne sont pas restaurées.
    fn plausible(&self) -> bool {
        self.width >= MIN_SIZE
            && self.height >= MIN_SIZE
            && self.width <= MAX_SIZE
            && self.height <= MAX_SIZE
            && self.x.is_finite()
            && self.y.is_finite()
            && self.x.abs() <= MAX_OFFSET
            && self.y.abs() <= MAX_OFFSET
    }
}

static PENDING: Mutex<Option<Geometry>> = Mutex::new(None);
static SAVING: AtomicBool = AtomicBool::new(false);

fn file_path(app: &AppHandle) -> Option<std::path::PathBuf> {
    app.path().app_config_dir().ok().map(|dir| dir.join(FILE))
}

/// La géométrie COURANTE de la fenêtre, en unités logiques (indépendantes de l'échelle d'affichage).
fn snapshot(window: &Window) -> Option<Geometry> {
    let scale = window.scale_factor().ok()?;
    let size = window.outer_size().ok()?;
    let position = window.outer_position().ok()?;
    Some(Geometry {
        width: size.width as f64 / scale,
        height: size.height as f64 / scale,
        x: position.x as f64 / scale,
        y: position.y as f64 / scale,
        maximized: window.is_maximized().unwrap_or(false),
    })
}

fn write(app: &AppHandle, geometry: &Geometry) {
    let Some(path) = file_path(app) else { return };
    let Ok(text) = serde_json::to_string(geometry) else { return };
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let tmp = path.with_extension("tmp");
    if std::fs::write(&tmp, text).is_ok() {
        let _ = std::fs::rename(&tmp, &path);
    }
}

/// À appeler sur chaque `Resized`/`Moved` de la fenêtre suivie : mémorise l'instantané et arme l'écriture différée.
/// Un seul fil d'écriture à la fois ; les événements arrivés pendant l'écriture sont repris à la boucle suivante.
/// Hors fenêtre principale ou sans géométrie lisible, on ne fait rien.
pub(crate) fn track(window: &Window, event: &WindowEvent) {
    if window.label() != "main" || !matches!(event, WindowEvent::Resized(_) | WindowEvent::Moved(_)) {
        return;
    }
    let Some(geometry) = snapshot(window) else { return };
    *PENDING.lock().unwrap() = Some(geometry);
    if SAVING.swap(true, Ordering::Relaxed) {
        return;
    }
    let app = window.app_handle().clone();
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(400));
        match PENDING.lock().unwrap().take() {
            Some(geometry) => write(&app, &geometry),
            None => {
                SAVING.store(false, Ordering::Relaxed);
                break;
            }
        }
    });
}

/// Rend à la fenêtre principale la géométrie mémorisée au lancement précédent. La position n'est reprise que
/// si elle tombe encore sur un écran connu (un moniteur débranché ne doit pas laisser la fenêtre introuvable).
pub(crate) fn restore(app: &tauri::App) {
    let Some(window) = app.get_webview_window("main") else { return };
    let Some(path) = file_path(app.handle()) else { return };
    let Ok(text) = std::fs::read_to_string(&path) else { return };
    let Ok(geometry) = serde_json::from_str::<Geometry>(&text) else { return };
    if !geometry.plausible() {
        eprintln!("[desk] géométrie mémorisée ignorée (valeurs hors bornes)");
        return;
    }
    let _ = window.set_size(Size::Logical(LogicalSize::new(geometry.width, geometry.height)));
    if on_screen(app, &window, geometry.x, geometry.y) {
        let _ = window.set_position(LogicalPosition::new(geometry.x, geometry.y));
    }
    if geometry.maximized {
        let _ = window.maximize();
    }
}

/// `true` si le coin haut-gauche logique (x, y) tombe dans la surface d'un moniteur connu.
fn on_screen(app: &tauri::App, window: &tauri::WebviewWindow, x: f64, y: f64) -> bool {
    let Ok(scale) = window.scale_factor() else { return true };
    let px = x * scale;
    let py = y * scale;
    app.available_monitors()
        .map(|monitors| {
            monitors.iter().any(|m| {
                let pos = m.position();
                let size = m.size();
                px >= pos.x as f64
                    && px < (pos.x + size.width as i32) as f64
                    && py >= pos.y as f64
                    && py < (pos.y + size.height as i32) as f64
            })
        })
        .unwrap_or(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn geo(width: f64, height: f64, x: f64, y: f64) -> Geometry {
        Geometry {
            width,
            height,
            x,
            y,
            maximized: false,
        }
    }

    #[test]
    fn une_geometrie_ordinaire_passe_et_les_aberrations_non() {
        assert!(geo(1280.0, 800.0, 100.0, 50.0).plausible());
        assert!(geo(MIN_SIZE, MIN_SIZE, -MAX_OFFSET, MAX_OFFSET).plausible(), "les bornes sont admises");
        for bad in [
            geo(MIN_SIZE - 1.0, 800.0, 0.0, 0.0),
            geo(1280.0, 100.0, 0.0, 0.0),
            geo(1280.0, 800.0, MAX_OFFSET + 1.0, 0.0),
            geo(1280.0, 800.0, f64::NAN, 0.0),
            geo(f64::INFINITY, 800.0, 0.0, 0.0),
        ] {
            assert!(!bad.plausible(), "{bad:?} aurait dû être refusée");
        }
    }

    #[test]
    fn la_geometrie_fait_l_aller_retour_json() {
        let mut g = geo(1440.5, 900.25, -320.0, 120.0);
        g.maximized = true;
        let relu: Geometry = serde_json::from_str(&serde_json::to_string(&g).unwrap()).unwrap();
        assert!(relu.plausible() && relu.maximized);
        assert_eq!((relu.width, relu.x), (1440.5, -320.0));
    }
}
