use std::collections::HashMap;
use std::time::{Duration, Instant};

use tauri::{Emitter, Manager, State, WebviewWindow};

use crate::vault::Vault;

#[tauri::command]
pub(crate) fn vault_all(vault: State<'_, Vault>) -> HashMap<String, String> {
    vault.all()
}

/// Écrit, puis annonce à toutes les fenêtres qui a écrit.
#[tauri::command]
pub(crate) fn vault_set(
    window: WebviewWindow,
    vault: State<'_, Vault>,
    key: String,
    value: Option<String>,
) -> Result<(), String> {
    if vault.set(&key, value)? {
        let _ = window.app_handle().emit("vault:changed", window.label());
    }
    Ok(())
}

/// Le propriétaire du verrou est l'étiquette de la fenêtre appelante, connue du processus.
#[tauri::command]
pub(crate) fn vault_lock(
    window: WebviewWindow,
    vault: State<'_, Vault>,
    name: String,
    ttl_ms: u64,
) -> bool {
    vault.lock(
        &name,
        window.label(),
        Duration::from_millis(ttl_ms),
        Instant::now(),
    )
}

#[tauri::command]
pub(crate) fn vault_unlock(window: WebviewWindow, vault: State<'_, Vault>, name: String) {
    vault.unlock(&name, window.label());
}
