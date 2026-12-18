mod host;
mod keychain;

use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_global_shortcut::{Code, Modifiers, Shortcut, ShortcutState};

/// Which screens the window shows. `full` (the default): the complete Cosmo Assistant web UI, hosted on this computer
/// (see host.rs). `workspace`: the lighter Cosmo Workspace screens built into the app. Set with COSMO_DESKTOP_UI.
fn full_os() -> bool {
    !matches!(std::env::var("COSMO_DESKTOP_UI").as_deref().map(str::trim), Ok("workspace"))
}

fn bring_forward(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let full = full_os();
    // Alt+Space anywhere brings Cosmo forward. The workspace screens register it themselves (and open their command
    // bar); for the hosted web UI the app does it here.
    let shortcuts = if full {
        tauri_plugin_global_shortcut::Builder::new()
            .with_shortcuts([Shortcut::new(Some(Modifiers::ALT), Code::Space)])
            .expect("Alt+Space shortcut")
            .with_handler(|app, _shortcut, event| {
                if event.state() == ShortcutState::Pressed {
                    bring_forward(app);
                }
            })
            .build()
    } else {
        tauri_plugin_global_shortcut::Builder::new().build()
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(shortcuts)
        .manage(host::Hosted::default())
        .invoke_handler(tauri::generate_handler![
            keychain::keychain_get,
            keychain::keychain_set,
            keychain::keychain_delete,
            keychain::web_session_set,
            keychain::web_session_delete
        ])
        .setup(move |app| {
            let page = if full { "host.html" } else { "index.html" };
            let mut builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::App(page.into()))
                .title("Cosmo Assistant")
                .inner_size(1280.0, 820.0)
                .min_inner_size(720.0, 520.0);
            if full {
                // Private web storage: nothing the web UI stores is written to disk. Its session lives in the keychain.
                let cfg = host::Config::from_env();
                builder = builder.incognito(true).initialization_script(host::session_bridge(&cfg, keychain::web_session()));
            }
            let window = builder.build()?;
            if full {
                let handle = app.handle().clone();
                std::thread::spawn(move || host::start(handle, window));
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while starting Cosmo Assistant");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            app.state::<host::Hosted>().stop_all(); // only what this app started
        }
    });
}
