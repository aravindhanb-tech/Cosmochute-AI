//! The Cosmo session in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service on Linux).
//! Never written to disk in plain text. Windows limits one credential to 2560 bytes (UTF-16), so the session is
//! stored in numbered parts plus a part count.

use keyring::Entry;

const DEFAULT_SERVICE: &str = "cosmo-workspace";

/// The keychain service name; COSMO_KEYCHAIN_SERVICE overrides it (tests use a throwaway name).
fn service() -> String {
    std::env::var("COSMO_KEYCHAIN_SERVICE").unwrap_or_else(|_| DEFAULT_SERVICE.to_string())
}
const PART_CHARS: usize = 1000;
const MAX_PARTS: usize = 32;

fn entry(name: &str) -> Result<Entry, String> {
    Entry::new(&service(), name).map_err(|e| e.to_string())
}

fn read(name: &str) -> Result<Option<String>, String> {
    match entry(name)?.get_password() {
        Ok(v) => Ok(Some(v)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

fn remove(name: &str) -> Result<(), String> {
    match entry(name)?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(e) => Err(e.to_string()),
    }
}

/// Which session a value belongs to: the workspace's own, or the full web UI's (hosted in the desktop window).
const WORKSPACE: &str = "session";
const WEB_UI: &str = "web-session";

fn clear_all(slot: &str) -> Result<(), String> {
    let count = read(&format!("{slot}.parts"))?.and_then(|n| n.parse::<usize>().ok()).unwrap_or(0).min(MAX_PARTS);
    for i in 0..count {
        remove(&format!("{slot}.{i}"))?;
    }
    remove(&format!("{slot}.parts"))
}

pub(crate) fn get(slot: &str) -> Result<Option<String>, String> {
    let Some(count) = read(&format!("{slot}.parts"))?.and_then(|n| n.parse::<usize>().ok()) else {
        return Ok(None);
    };
    if count == 0 || count > MAX_PARTS {
        return Ok(None);
    }
    let mut out = String::new();
    for i in 0..count {
        match read(&format!("{slot}.{i}"))? {
            Some(part) => out.push_str(&part),
            None => return Ok(None), // incomplete: treat as signed out
        }
    }
    Ok(Some(out))
}

fn set(slot: &str, secret: &str) -> Result<(), String> {
    let chars: Vec<char> = secret.chars().collect();
    let parts: Vec<String> = chars.chunks(PART_CHARS).map(|c| c.iter().collect()).collect();
    if parts.is_empty() || parts.len() > MAX_PARTS {
        return Err("The session is too large to store in the keychain.".into());
    }
    clear_all(slot)?;
    for (i, p) in parts.iter().enumerate() {
        entry(&format!("{slot}.{i}"))?.set_password(p).map_err(|e| e.to_string())?;
    }
    entry(&format!("{slot}.parts"))?.set_password(&parts.len().to_string()).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn keychain_get() -> Result<Option<String>, String> {
    get(WORKSPACE)
}

#[tauri::command]
pub fn keychain_set(secret: String) -> Result<(), String> {
    set(WORKSPACE, &secret)
}

#[tauri::command]
pub fn keychain_delete() -> Result<(), String> {
    clear_all(WORKSPACE)
}

/// The full web UI's session (its token and signed-in user), kept here instead of the web view's storage.
pub(crate) fn web_session() -> Option<String> {
    get(WEB_UI).ok().flatten()
}

#[tauri::command]
pub fn web_session_set(value: String) -> Result<(), String> {
    set(WEB_UI, &value)
}

#[tauri::command]
pub fn web_session_delete() -> Result<(), String> {
    clear_all(WEB_UI)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Real OS keychain round-trips under a throwaway service name (removed at the end).
    #[test]
    fn stores_reads_and_clears_a_large_session() {
        std::env::set_var("COSMO_KEYCHAIN_SERVICE", format!("cosmo-workspace-test-{}", std::process::id()));
        assert_eq!(keychain_get().unwrap(), None, "starts empty");
        // bigger than one Windows credential (2560 bytes as UTF-16): must be split and joined back exactly
        let big: String = (0..5000).map(|i| char::from(b'a' + (i % 26) as u8)).collect::<String>() + "é✓";
        keychain_set(big.clone()).unwrap();
        assert_eq!(keychain_get().unwrap().as_deref(), Some(big.as_str()));
        // a smaller session replaces it completely (no stale parts)
        keychain_set("{\"token\":\"t\"}".into()).unwrap();
        assert_eq!(keychain_get().unwrap().as_deref(), Some("{\"token\":\"t\"}"));
        keychain_delete().unwrap();
        assert_eq!(keychain_get().unwrap(), None, "signed out");
        keychain_delete().unwrap(); // deleting twice is fine
        // the web UI's session has its own slot: storing or clearing one never touches the other
        keychain_set("workspace".into()).unwrap();
        web_session_set("{\"token\":\"w\"}".into()).unwrap();
        assert_eq!(web_session().as_deref(), Some("{\"token\":\"w\"}"));
        web_session_delete().unwrap();
        assert_eq!(web_session(), None);
        assert_eq!(keychain_get().unwrap().as_deref(), Some("workspace"));
        keychain_delete().unwrap();
    }
}
