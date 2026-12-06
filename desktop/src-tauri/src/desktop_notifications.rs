use super::{DesktopState, Sidecar, IO_TIMEOUT, STARTUP_TIMEOUT};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::Write;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, UserAttentionType};

#[derive(Default)]
struct Routing {
    viewing: HashMap<String, u64>,
    owners: HashMap<u64, String>,
    pending: HashMap<String, u64>,
}

pub struct Notices {
    routing: Mutex<Routing>,
    running: AtomicBool,
}

impl Notices {
    pub fn new() -> Self {
        Self { routing: Mutex::new(Routing::default()), running: AtomicBool::new(true) }
    }

    pub fn viewing(&self, label: &str, task: Option<u64>) {
        let mut routes = self.routing.lock().unwrap();
        if let Some(task) = task {
            routes.viewing.insert(label.to_owned(), task);
        } else {
            routes.viewing.remove(label);
        }
    }

    pub fn submitted(&self, label: &str, task: u64) {
        self.routing.lock().unwrap().owners.insert(task, label.to_owned());
    }

    pub fn destroyed(&self, label: &str) {
        let mut routes = self.routing.lock().unwrap();
        routes.viewing.remove(label);
        routes.owners.retain(|_, owner| owner != label);
        routes.pending.remove(label);
    }

    pub fn take_target(&self, label: &str) -> Option<u64> {
        self.routing.lock().unwrap().pending.remove(label)
    }

    pub fn shutdown(&self) {
        self.running.store(false, Ordering::Relaxed);
    }
}

fn parse_target(url: &str) -> Option<(u64, &str)> {
    let (task, label) = url.strip_prefix("liancode://notification/")?.split_once('/')?;
    let task: u64 = task.parse().ok()?;
    let workbench = label.strip_prefix("workbench-").is_some_and(|number| {
        !number.is_empty() && number.len() <= 20 && number.bytes().all(|byte| byte.is_ascii_digit())
    });
    (task > 0 && task < (1 << 53) && (label == "main" || workbench)).then_some((task, label))
}

pub fn activate(app: &AppHandle, url: &str) {
    let Some((task, label)) = parse_target(url) else { return };
    let window = app.get_webview_window(label)
        .or_else(|| app.get_webview_window("main"))
        .or_else(|| app.webview_windows().into_values().next());
    if let Some(window) = window {
        app.state::<Notices>().routing.lock().unwrap().pending.insert(window.label().into(), task);
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
        let _ = window.request_user_attention(None);
        let _ = window.emit("desktop-notification-open", ());
    }
}

pub fn watch(app: AppHandle) {
    std::thread::spawn(move || {
        let mut cursor: Option<u64> = None;
        while app.state::<Notices>().running.load(Ordering::Relaxed) {
            let result = (|| -> std::io::Result<()> {
                let state = app.state::<DesktopState>();
                let sidecar = state.inner().as_ref().map_err(|error| std::io::Error::other(error.clone()))?;
                let address = sidecar.address(Instant::now() + STARTUP_TIMEOUT)
                    .map_err(|error| std::io::Error::other(error.to_string()))?;
                let mut reader = Sidecar::connect(address, &sidecar.token, IO_TIMEOUT)?;
                reader.get_ref().set_read_timeout(Some(Duration::from_secs(8)))?;
                writeln!(reader.get_mut(), "{}", json!({"op":"subscribe","notifications":true,"last_seq":cursor}))?;
                while app.state::<Notices>().running.load(Ordering::Relaxed) {
                    let frame = Sidecar::read_frame(&mut reader)?;
                    if frame["ok"] != true {
                        return Err(std::io::Error::other("notification stream unavailable"));
                    }
                    if let Some(notices) = frame["notices"].as_array() {
                        for notice in notices {
                            if notice["seq"].as_u64().is_some_and(|seq| cursor.is_none_or(|last| seq > last)) {
                                show(&app, sidecar, notice);
                            }
                        }
                    }
                    cursor = frame["cursor"].as_u64().or(cursor);
                }
                Ok(())
            })();
            if result.is_err() {
                std::thread::sleep(Duration::from_millis(500));
            }
        }
    });
}

fn show(app: &AppHandle, sidecar: &Sidecar, notice: &Value) {
    let (Some(task), Some(title), Some(body)) =
        (notice["task"].as_u64(), notice["title"].as_str(), notice["body"].as_str()) else { return };
    let state = app.state::<Notices>();
    let (owner, viewing) = {
        let routes = state.routing.lock().unwrap();
        let viewing: Vec<_> = routes.viewing.iter().filter(|(_, id)| **id == task)
            .map(|(label, _)| label.clone()).collect();
        (routes.owners.get(&task).cloned(), viewing)
    };
    if viewing.iter().filter_map(|label| app.get_webview_window(label))
        .any(|window| window.is_focused().unwrap_or_default()) {
        return;
    }
    let window = owner.as_deref().and_then(|label| app.get_webview_window(label))
        .or_else(|| viewing.iter().find_map(|label| app.get_webview_window(label)))
        .or_else(|| app.get_webview_window("main"))
        .or_else(|| app.webview_windows().into_values().next());
    let Some(window) = window else { return };
    if window.is_focused().unwrap_or(true) {
        return;
    }
    let started = Instant::now();
    let attention = window.request_user_attention(Some(if title == "LianCode 需要你的批准" {
        UserAttentionType::Critical
    } else {
        UserAttentionType::Informational
    }));
    let link = format!("liancode://notification/{task}/{}", window.label());
    let toast = show_native(app, title, body, &link);
    let mut status = sidecar.status.0.lock().unwrap();
    status.record("desktop_attention", if attention.is_ok() { "requested" } else { "unavailable" }, started.elapsed());
    status.record("desktop_notification", toast.err().unwrap_or("submitted"), started.elapsed());
}

#[cfg(windows)]
fn escape_xml(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
        .replace('"', "&quot;").replace('\'', "&apos;")
}

#[cfg(windows)]
fn show_native(app: &AppHandle, title: &str, body: &str, link: &str) -> Result<(), &'static str> {
    use windows::core::HSTRING;
    use windows::Data::Xml::Dom::XmlDocument;
    use windows::UI::Notifications::{ToastNotification, ToastNotificationManager};
    use windows::Win32::System::WinRT::{RoInitialize, RoUninitialize, RO_INIT_MULTITHREADED};

    let registered_exe = windows_registry::CLASSES_ROOT.open(r"liancode\shell\open\command")
        .and_then(|key| key.get_string(""))
        .ok()
        .and_then(|command| {
            let (path, args) = command.strip_prefix('"')?.split_once('"')?;
            (args.trim() == "\"%1\"").then(|| std::fs::canonicalize(path).ok()).flatten()
        });
    let running_exe = std::env::current_exe().and_then(std::fs::canonicalize).ok();
    if !matches!((registered_exe.as_ref(), running_exe.as_ref()), (Some(registered), Some(running)) if registered == running) {
        return Err("activation_protocol_unavailable");
    }
    unsafe { RoInitialize(RO_INIT_MULTITHREADED) }.map_err(|_| "winrt_init_failed")?;
    let result = (|| {
        let xml = XmlDocument::new().map_err(|_| "toast_xml_failed")?;
        xml.LoadXml(&HSTRING::from(format!(
            r#"<toast activationType="protocol" launch="{}"><visual><binding template="ToastGeneric"><text>{}</text><text>{}</text></binding></visual></toast>"#,
            escape_xml(link), escape_xml(title), escape_xml(body)
        ))).map_err(|_| "toast_xml_failed")?;
        let notifier = ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(app.config().identifier.as_str()))
            .map_err(|_| "toast_notifier_failed")?;
        let notice = ToastNotification::CreateToastNotification(&xml).map_err(|_| "toast_creation_failed")?;
        notifier.Show(&notice).map_err(|_| "toast_delivery_failed")
    })();
    unsafe { RoUninitialize() };
    result
}

#[cfg(not(windows))]
fn show_native(app: &AppHandle, title: &str, body: &str, link: &str) -> Result<(), &'static str> {
    use tauri_plugin_notification::NotificationExt;
    app.notification().builder().title(title).body(body).extra("target", link).show().map_err(|_| "toast_delivery_failed")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_notification_navigation_targets() {
        assert_eq!(parse_target("liancode://notification/42/workbench-2"), Some((42, "workbench-2")));
        assert_eq!(parse_target("liancode://notification/1/main"), Some((1, "main")));
        for invalid in ["liancode://notification/0/main", "liancode://notification/9007199254740992/main",
                        "liancode://notification/1/main?approve=true", "liancode://notification/1/other",
                        "liancode://notification/1/workbench-", "https://notification/1/main"] {
            assert!(parse_target(invalid).is_none(), "{invalid}");
        }
    }
}
