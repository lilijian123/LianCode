fn main() {
    println!("cargo:rerun-if-changed=../dist");
    let manifest = tauri_build::AppManifest::new().commands(&[
        "desktop_request",
        "desktop_session_stream",
        "desktop_stop_stream",
        "pick_project",
        "open_workbench_window",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("Tauri build configuration failed");
}
