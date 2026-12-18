fn main() {
    // Declaring the app's own commands makes each one a permission that a capability must grant (capabilities/):
    // the workspace screens get the keychain_* commands; the hosted web UI only gets to save and clear its session.
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(&[
        "keychain_get",
        "keychain_set",
        "keychain_delete",
        "web_session_set",
        "web_session_delete",
    ])))
    .expect("failed to run the Tauri build script");
}
