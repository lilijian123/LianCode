fn main() {
    println!("cargo:rerun-if-changed=../dist");
    let manifest = tauri_build::AppManifest::new().commands(&[
        "desktop_request",
        "desktop_service_ready",
        "desktop_service_log",
        "show_prepared_window",
        "window_drag_threshold",
        "begin_window_drag",
        "snap_button_owner",
        "desktop_session_stream",
        "desktop_stop_stream",
        "take_notification_target",
        "pick_project",
        "save_diagnostics",
        "open_workbench_window",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("Tauri build configuration failed");
}
