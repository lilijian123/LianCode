#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::collections::HashMap;
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{Manager, RunEvent, State, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::DialogExt;

const IO_TIMEOUT: Duration = Duration::from_secs(5);

struct SidecarProcess(Child);

impl Drop for SidecarProcess {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if matches!(self.0.try_wait(), Ok(Some(_))) {
                return;
            }
            thread::sleep(Duration::from_millis(25));
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

struct Sidecar {
    address: SocketAddr,
    token: String,
    process: Mutex<Option<SidecarProcess>>,
    picked_projects: Mutex<HashMap<String, String>>,
}

impl Sidecar {
    fn start(app: &tauri::App) -> Result<Self, String> {
        let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let venv = source.join(if cfg!(windows) {
            ".venv/Scripts/python.exe"
        } else {
            ".venv/bin/python"
        });
        let python = env::var_os("LIANCODE_PYTHON").unwrap_or_else(|| {
            if venv.is_file() {
                venv.into_os_string()
            } else if cfg!(windows) {
                "python.exe".into()
            } else {
                "python3".into()
            }
        });
        let database = match env::var_os("LIANCODE_DATABASE") {
            Some(path) => std::path::absolute(path).map_err(|error| error.to_string())?,
            None => {
                let data_directory = match env::var_os("LOCALAPPDATA") {
                    Some(directory) => Path::new(&directory).join("LianCode"),
                    None => app.path().app_local_data_dir().map_err(|error| error.to_string())?,
                };
                data_directory.join("liancode.db")
            }
        };
        let mut random = [0; 32];
        getrandom::fill(&mut random).map_err(|error| error.to_string())?;
        let token: String = random.iter().map(|byte| format!("{byte:02x}")).collect();

        let mut command = Command::new(python);
        command
            .args(["-m", "liancode.agent.sidecar", "--desktop-bridge", "--store"])
            .arg(database)
            .args(["--port", "0"])
            .env("LIANCODE_SESSION_TOKEN", &token)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        if source.join("liancode").is_dir() {
            command.current_dir(source);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;

            const CREATE_NO_WINDOW: u32 = 0x08000000;
            command.creation_flags(CREATE_NO_WINDOW);
        }

        let child = command.spawn().map_err(|error| format!("无法启动 Python：{error}"))?;
        let mut process = SidecarProcess(child);
        let stdout = process.0.stdout.take().expect("sidecar stdout is piped");
        let (ready, startup) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut line = String::new();
            let result = BufReader::new(stdout).read_line(&mut line).map(|_| line);
            let _ = ready.send(result);
        });
        let line = startup
            .recv_timeout(Duration::from_secs(30))
            .map_err(|_| "本机会话服务启动超时".to_string())?
            .map_err(|error| error.to_string())?;
        let endpoint: Value = serde_json::from_str(&line).map_err(|_| {
            "无法启动本机会话服务，请检查 Python 环境和数据库是否被占用".to_string()
        })?;
        let port = endpoint["port"]
            .as_u64()
            .and_then(|port| u16::try_from(port).ok())
            .filter(|port| *port != 0 && endpoint["host"] == "127.0.0.1")
            .ok_or_else(|| "本机会话服务返回了无效端口".to_string())?;

        Ok(Self {
            address: (Ipv4Addr::LOCALHOST, port).into(),
            token,
            process: Mutex::new(Some(process)),
            picked_projects: Mutex::new(HashMap::new()),
        })
    }

    fn request(&self, window_label: &str, request: Value) -> Result<Value, String> {
        let operation = request["op"].as_str().unwrap_or_default();
        match operation {
            "workspace" | "new_task" | "rename_task" | "select_workspace" | "save_model" | "set_task_model"
            | "test_model" | "list_tasks" | "submit" | "snapshot" | "events" | "stop"
            | "approve" | "list_extensions" | "save_extension" | "delete_extension" | "test_mcp"
            | "list_memory" | "save_memory" | "delete_memory" | "tool_catalog" | "tool_setting"
            | "automation" | "automation_action" | "provider_list" | "provider_save"
            | "provider_discover" | "provider_activate" | "provider_test" | "create_project"
            | "update_project" | "delete_project" | "move_task" | "delete_task" => {}
            "add_project" => {
                let picked = self.picked_projects.lock().expect("project picker lock poisoned");
                if !picked
                    .get(window_label)
                    .is_some_and(|path| Some(path.as_str()) == request["path"].as_str())
                {
                    return Err("请使用目录选择器打开项目".into());
                }
            }
            _ => return Err("未知的本机会话操作".into()),
        }

        let result = (|| -> std::io::Result<Value> {
            let stream = TcpStream::connect_timeout(&self.address, IO_TIMEOUT)?;
            stream.set_read_timeout(Some(IO_TIMEOUT))?;
            stream.set_write_timeout(Some(IO_TIMEOUT))?;
            let mut reader = BufReader::new(stream);
            let mut response = String::new();
            writeln!(reader.get_mut(), "{}", json!({"op": "auth", "token": self.token}))?;
            reader.read_line(&mut response)?;
            let authenticated: Value = serde_json::from_str(&response)?;
            if authenticated["ok"] != true {
                return Err(std::io::Error::other("本机会话服务认证失败"));
            }
            if matches!(operation, "test_model" | "test_mcp" | "provider_test" | "provider_discover") {
                reader.get_ref().set_read_timeout(Some(Duration::from_secs(65)))?;
            }
            response.clear();
            writeln!(reader.get_mut(), "{request}")?;
            reader.read_line(&mut response)?;
            Ok(serde_json::from_str(&response)?)
        })();
        result.map_err(|error| format!("本机会话请求失败：{error}"))
    }
}

type DesktopState = Result<Sidecar, String>;

#[tauri::command]
async fn desktop_request(window: tauri::WebviewWindow, request: Value) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state = window.state::<DesktopState>();
        state.inner().as_ref().map_err(Clone::clone)?.request(window.label(), request)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn pick_project(window: tauri::WebviewWindow) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state: State<DesktopState> = window.state();
        let sidecar = state.inner().as_ref().map_err(Clone::clone)?;
        let path = window
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("选择项目目录")
            .blocking_pick_folder();
        let path = path
            .map(|path| {
                path.into_path()
                    .map_err(|error| error.to_string())?
                    .into_os_string()
                    .into_string()
                    .map_err(|_| "目录路径包含无法显示的字符".to_string())
            })
            .transpose()?;
        let mut picked = sidecar.picked_projects.lock().expect("project picker lock poisoned");
        if let Some(path) = &path {
            picked.insert(window.label().to_owned(), path.clone());
        } else {
            picked.remove(window.label());
        }
        Ok(path)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn open_workbench_window(app: tauri::AppHandle) -> Result<(), String> {
    static NEXT_WORKBENCH: AtomicU64 = AtomicU64::new(1);
    let mut config = app
        .config()
        .app
        .windows
        .iter()
        .find(|window| window.label == "main")
        .expect("main window must be configured")
        .clone();
    let number = NEXT_WORKBENCH.fetch_add(1, Ordering::Relaxed);
    config.label = format!("workbench-{number}");
    WebviewWindowBuilder::from_config(&app, &config)
        .and_then(|builder| builder.build())
        .map(|_| ())
        .map_err(|error| format!("无法打开新工作台窗口：{error}"))
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            app.manage(Sidecar::start(app));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            desktop_request,
            pick_project,
            open_workbench_window
        ])
        .on_window_event(|window, event| {
            if matches!(event, WindowEvent::Destroyed) {
                if let Ok(sidecar) = window.state::<DesktopState>().inner().as_ref() {
                    sidecar
                        .picked_projects
                        .lock()
                        .expect("project picker lock poisoned")
                        .remove(window.label());
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("failed to initialize LianCode")
        .run(|app, event| {
            if matches!(event, RunEvent::Exit) {
                if let Ok(sidecar) = app.state::<DesktopState>().inner().as_ref() {
                    let process = sidecar.process.lock().expect("sidecar process lock poisoned").take();
                    drop(process);
                }
            }
        });
}
