//! Backends de stockage des jetons : trousseau système et repli mémoire.

use std::collections::HashMap;
use std::sync::Mutex;

use super::tokens::Tokens;

/// Le nom sous lequel l'application range ses secrets dans le trousseau.
const SERVICE: &str = "xcore-doctype-desk";

/// Où les jetons sont réellement rangés. Le repli mémoire est annoncé comme tel.
pub(crate) trait Backend: Send + Sync {
    fn read(&self, account: &str) -> Option<String>;
    fn write(&self, account: &str, value: &str) -> Result<(), String>;
    fn clear(&self, account: &str);
}

/// Le trousseau de l'OS.
pub(crate) struct Keyring;

impl Backend for Keyring {
    fn read(&self, account: &str) -> Option<String> {
        keyring::Entry::new(SERVICE, account)
            .ok()?
            .get_password()
            .ok()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        keyring::Entry::new(SERVICE, account)
            .map_err(|e| e.to_string())?
            .set_password(value)
            .map_err(|e| e.to_string())
    }

    fn clear(&self, account: &str) {
        if let Ok(entry) = keyring::Entry::new(SERVICE, account) {
            let _ = entry.delete_credential();
        }
    }
}

/// Le repli : la mémoire du processus. La session part à la fermeture.
#[derive(Default)]
pub(crate) struct Memory(Mutex<HashMap<String, String>>);

impl Backend for Memory {
    fn read(&self, account: &str) -> Option<String> {
        self.0.lock().expect("coffre").get(account).cloned()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        self.0
            .lock()
            .expect("coffre")
            .insert(account.to_string(), value.to_string());
        Ok(())
    }

    fn clear(&self, account: &str) {
        self.0.lock().expect("coffre").remove(account);
    }
}

pub(crate) struct Secrets {
    backend: Box<dyn Backend>,
    /// L'origine du serveur : le compte sous lequel le trousseau range cette session.
    account: String,
    /// Le trousseau de l'OS répond-il ? Faux = repli mémoire, et le Desk l'annonce.
    pub available: bool,
}

impl Secrets {
    /// Ouvre le trousseau pour cette origine, ou retombe en mémoire s'il ne répond pas.
    pub(crate) fn open(account: &str) -> Self {
        let probe = Keyring;
        match probe.write(account, "") {
            Ok(()) => {
                probe.clear(account);
                Self {
                    backend: Box::new(Keyring),
                    account: account.to_string(),
                    available: true,
                }
            }
            Err(_) => Self {
                backend: Box::new(Memory::default()),
                account: account.to_string(),
                available: false,
            },
        }
    }

    #[cfg(test)]
    pub(crate) fn with_backend(backend: Box<dyn Backend>, account: &str, available: bool) -> Self {
        Self {
            backend,
            account: account.to_string(),
            available,
        }
    }

    pub(crate) fn load(&self) -> Option<Tokens> {
        let raw = self.backend.read(&self.account)?;
        serde_json::from_str(&raw).ok()
    }

    pub(crate) fn save(&self, tokens: &Tokens) -> Result<(), String> {
        tokens.check()?;
        let raw = serde_json::to_string(tokens).map_err(|e| e.to_string())?;
        self.backend.write(&self.account, &raw)
    }

    pub(crate) fn clear(&self) {
        self.backend.clear(&self.account);
    }
}
