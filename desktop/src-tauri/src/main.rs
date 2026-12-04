#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::collections::HashMap;
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{Manager, RunEvent, State, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::DialogExt;

const IO_TIMEOUT: Duration = Duration::from_secs(5);
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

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
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;

            // A virtualenv Python launcher can own a second interpreter process.
            if matches!(self.0.try_wait(), Ok(None)) {
                let _ = Command::new("taskkill.exe")
                    .args(["/F", "/T", "/PID", &self.0.id().to_string()])
                    .creation_flags(CREATE_NO_WINDOW)
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status();
            }
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

struct Sidecar {
    address: Arc<Mutex<Option<SocketAddr>>>,
    token: String,
    stop: Mutex<Option<mpsc::Sender<()>>>,
    supervisor: Mutex<Option<thread::JoinHandle<()>>>,
    streams: Mutex<HashMap<(String, String), Option<TcpStream>>>,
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
        let embedded = app.path().resource_dir().map_err(|error| error.to_string())?.join(if cfg!(windows) {
            "python/python.exe"
        } else {
            "python/bin/python3.13"
        });
        let (python, portable) = if let Some(python) = env::var_os("LIANCODE_PYTHON") {
            (python, false)
        } else if embedded.is_file() {
            (embedded.into_os_string(), true)
        } else {
            let python = if venv.is_file() {
                venv.into_os_string()
            } else if cfg!(windows) {
                "python.exe".into()
            } else {
                "python3".into()
            };
            (python, false)
        };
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
        if portable {
            command.arg("-I").arg("-B");
        }
        command
            .args(["-m", "liancode.agent.sidecar", "--desktop-bridge", "--store"])
            .arg(database)
            .args(["--port", "0"])
            .env("LIANCODE_SESSION_TOKEN", &token)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        if !portable && source.join("liancode").is_dir() {
            command.current_dir(source);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;

            command.creation_flags(CREATE_NO_WINDOW);
        }

        let address = Arc::new(Mutex::new(None));
        let (stop, shutdown) = mpsc::channel();
        let endpoint = Arc::clone(&address);
        let heartbeat_token = token.clone();
        let supervisor = thread::spawn(move || {
            let mut delay = Duration::from_millis(250);
            loop {
                if let Ok((address, mut process)) = Self::launch(&mut command, &shutdown) {
                    *endpoint.lock().unwrap() = Some(address);
                    let mut misses = 0;
                    while matches!(shutdown.recv_timeout(Duration::from_secs(2)), Err(mpsc::RecvTimeoutError::Timeout)) {
                        if !matches!(process.0.try_wait(), Ok(None)) {
                            break;
                        }
                        let alive = Self::connect(address, &heartbeat_token, Duration::from_secs(3))
                            .and_then(|mut reader| Self::exchange(&mut reader, &json!({"op": "ping"})))
                            .is_ok_and(|response| response["ok"] == true);
                        if alive {
                            misses = 0;
                            delay = Duration::from_millis(250);
                        } else {
                            misses += 1;
                            if misses == 2 {
                                break;
                            }
                        }
                    }
                    *endpoint.lock().unwrap() = None;
                    drop(process);
                    if !matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) {
                        return;
                    }
                }
                if !matches!(shutdown.recv_timeout(delay), Err(mpsc::RecvTimeoutError::Timeout)) {
                    return;
                }
                delay = (delay * 2).min(Duration::from_secs(8));
            }
        });
        Ok(Self {
            address,
            token,
            stop: Mutex::new(Some(stop)),
            supervisor: Mutex::new(Some(supervisor)),
            streams: Mutex::new(HashMap::new()),
            picked_projects: Mutex::new(HashMap::new()),
        })
    }

    fn launch(command: &mut Command, shutdown: &mpsc::Receiver<()>) -> Result<(SocketAddr, SidecarProcess), String> {
        let child = command.spawn().map_err(|error| format!("无法启动 Python：{error}"))?;
        let mut process = SidecarProcess(child);
        let stdout = process.0.stdout.take().expect("sidecar stdout is piped");
        let (ready, startup) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut line = String::new();
            let result = BufReader::new(stdout).read_line(&mut line).map(|_| line);
            let _ = ready.send(result);
        });
        let deadline = Instant::now() + Duration::from_secs(30);
        let line = loop {
            match startup.recv_timeout(Duration::from_millis(100)) {
                Ok(line) => break line.map_err(|error| error.to_string())?,
                Err(mpsc::RecvTimeoutError::Timeout)
                    if Instant::now() < deadline && matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) => {}
                _ => return Err("本机会话服务启动中断或超时".into()),
            }
        };
        let endpoint: Value = serde_json::from_str(&line).map_err(|_| {
            "无法启动本机会话服务，请检查 Python 环境和数据库是否被占用".to_string()
        })?;
        let port = endpoint["port"]
            .as_u64()
            .and_then(|port| u16::try_from(port).ok())
            .filter(|port| *port != 0 && endpoint["host"] == "127.0.0.1")
            .ok_or_else(|| "本机会话服务返回了无效端口".to_string())?;

        Ok(((Ipv4Addr::LOCALHOST, port).into(), process))
    }

    fn connect(address: SocketAddr, token: &str, timeout: Duration) -> std::io::Result<BufReader<TcpStream>> {
        let stream = TcpStream::connect_timeout(&address, timeout)?;
        stream.set_read_timeout(Some(timeout))?;
        stream.set_write_timeout(Some(timeout))?;
        let mut reader = BufReader::new(stream);
        let authenticated = Self::exchange(&mut reader, &json!({"op": "auth", "token": token}))?;
        if authenticated["ok"] != true {
            return Err(std::io::Error::other("本机会话服务认证失败"));
        }
        Ok(reader)
    }

    fn exchange(reader: &mut BufReader<TcpStream>, request: &Value) -> std::io::Result<Value> {
        writeln!(reader.get_mut(), "{request}")?;
        Self::read_frame(reader)
    }

    fn read_frame(reader: &mut BufReader<TcpStream>) -> std::io::Result<Value> {
        let mut response = String::new();
        if reader.read_line(&mut response)? == 0 {
            return Err(std::io::ErrorKind::UnexpectedEof.into());
        }
        Ok(serde_json::from_str(&response)?)
    }

    fn address(&self) -> std::io::Result<SocketAddr> {
        self.address.lock().unwrap().ok_or_else(|| std::io::Error::other("正在重连本机会话服务"))
    }

    fn stream(&self, key: &(String, String), task: Option<u64>, last_seq: u64,
              channel: tauri::ipc::Channel<Value>) -> Result<(), String> {
        let result = (|| -> std::io::Result<()> {
            let mut reader = Self::connect(self.address()?, &self.token, IO_TIMEOUT)?;
            {
                let mut streams = self.streams.lock().unwrap();
                let Some(socket) = streams.get_mut(key) else {
                    return Ok(());
                };
                *socket = Some(reader.get_ref().try_clone()?);
            }
            reader.get_ref().set_read_timeout(Some(Duration::from_secs(12)))?;
            writeln!(reader.get_mut(), "{}", json!({"op": "subscribe", "task": task, "last_seq": last_seq}))?;
            loop {
                let frame = Self::read_frame(&mut reader)?;
                let closed = frame["ok"] != true;
                if frame["heartbeat"] != true {
                    channel.send(frame).map_err(std::io::Error::other)?;
                }
                if closed {
                    return Ok(());
                }
            }
        })();
        self.streams.lock().unwrap().remove(key);
        result.map_err(|error| error.to_string())
    }

    fn stop_stream(&self, key: &(String, String)) {
        if let Some(Some(socket)) = self.streams.lock().unwrap().remove(key) {
            let _ = socket.shutdown(Shutdown::Both);
        }
    }

    fn shutdown(&self) {
        drop(self.stop.lock().unwrap().take());
        if let Some(supervisor) = self.supervisor.lock().unwrap().take() {
            let _ = supervisor.join();
        }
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
            | "update_project" | "delete_project" | "move_task" | "delete_task"
            | "rollback_preview" | "rollback_apply" | "context_search" | "branch"
            | "queue" | "steer" | "queue_next" | "read_project_file" => {}
            "search_get" | "search_save" | "search_test" | "budget_get" | "budget_save" => {}
            "project_files" | "project_file" | "project_file_open" => {}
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
            let mut reader = Self::connect(self.address()?, &self.token, IO_TIMEOUT)?;
            if matches!(operation, "test_model" | "test_mcp" | "provider_test" | "provider_discover"
                | "rollback_preview" | "rollback_apply" | "search_test" | "project_files" | "project_file") {
                reader.get_ref().set_read_timeout(Some(Duration::from_secs(120)))?;
            }
            Self::exchange(&mut reader, &request)
        })();
        result.map_err(|error| format!("本机会话请求失败：{error}"))
    }
}

type DesktopState = Result<Sidecar, String>;

#[tauri::command]
async fn desktop_session_stream(window: tauri::WebviewWindow, task: Option<u64>, last_seq: u64,
                                stream_id: String, channel: tauri::ipc::Channel<Value>) -> Result<(), String> {
    let key = (window.label().to_owned(), stream_id);
    window.state::<DesktopState>().inner().as_ref().map_err(Clone::clone)?
        .streams.lock().unwrap().insert(key.clone(), None);
    tauri::async_runtime::spawn_blocking(move || {
        window.state::<DesktopState>().inner().as_ref().map_err(Clone::clone)?
            .stream(&key, task, last_seq, channel)
    }).await.map_err(|error| error.to_string())?
}

#[tauri::command]
fn desktop_stop_stream(window: tauri::WebviewWindow, stream_id: String) {
    if let Ok(sidecar) = window.state::<DesktopState>().inner().as_ref() {
        sidecar.stop_stream(&(window.label().to_owned(), stream_id));
    }
}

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
            desktop_session_stream,
            desktop_stop_stream,
            pick_project,
            open_workbench_window
        ])
        .on_window_event(|window, event| {
            if matches!(event, WindowEvent::Destroyed) {
                if let Ok(sidecar) = window.state::<DesktopState>().inner().as_ref() {
                    sidecar.streams.lock().unwrap().retain(|(label, _), socket| {
                        if label != window.label() {
                            return true;
                        }
                        if let Some(socket) = socket {
                            let _ = socket.shutdown(Shutdown::Both);
                        }
                        false
                    });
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
                    sidecar.shutdown();
                }
            }
        });
}
