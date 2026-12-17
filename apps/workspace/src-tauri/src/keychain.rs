//! The Cosmo session in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service on Linux).
//! Never written to disk in plain text. Windows limits one credential to 2560 bytes (UTF-16), so the session is
//! stored in numbered parts plus a part count.

use keyring::Entry;

const SERVICE: &str = "cosmo-workspace";
const PART_CHARS: usize = 1000;
const MAX_PARTS: usize = 32;

fn entry(name: &str) -> Result<Entry, String> {
    Entry::new(SERVICE, name).map_err(|e| e.to_string())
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

fn clear_all() -> Result<(), String> {
    let count = read("session.parts")?.and_then(|n| n.parse::<usize>().ok()).unwrap_or(0).min(MAX_PARTS);
    for i in 0..count {
        remove(&format!("session.{i}"))?;
    }
    remove("session.parts")
}

#[tauri::command]
pub fn keychain_get() -> Result<Option<String>, String> {
    let Some(count) = read("session.parts")?.and_then(|n| n.parse::<usize>().ok()) else {
        return Ok(None);
    };
    if count == 0 || count > MAX_PARTS {
        return Ok(None);
    }
    let mut out = String::new();
    for i in 0..count {
        match read(&format!("session.{i}"))? {
            Some(part) => out.push_str(&part),
            None => return Ok(None), // incomplete: treat as signed out
        }
    }
    Ok(Some(out))
}

#[tauri::command]
pub fn keychain_set(secret: String) -> Result<(), String> {
    let chars: Vec<char> = secret.chars().collect();
    let parts: Vec<String> = chars.chunks(PART_CHARS).map(|c| c.iter().collect()).collect();
    if parts.is_empty() || parts.len() > MAX_PARTS {
        return Err("The session is too large to store in the keychain.".into());
    }
    clear_all()?;
    for (i, p) in parts.iter().enumerate() {
        entry(&format!("session.{i}"))?.set_password(p).map_err(|e| e.to_string())?;
    }
    entry("session.parts")?.set_password(&parts.len().to_string()).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn keychain_delete() -> Result<(), String> {
    clear_all()
}
