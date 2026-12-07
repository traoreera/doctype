//! Point d’entrée Rust de l’application de bureau du Desk.

mod app;
mod commands;
mod network;
mod policy;
mod session;
mod vault;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    app::run();
}
