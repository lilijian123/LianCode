#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod window_drag;
mod desktop_notifications;
use desktop_notifications::Notices;
use window_drag::{begin_window_drag, snap_button_owner, window_drag_threshold};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::env;
use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{Manager, RunEvent, State, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::DialogExt;

const IO_TIMEOUT: Duration = Duration::from_secs(5);
const STARTUP_TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Default)]
struct ServiceStatus {
    address: Option<SocketAddr>,
    error: Option<Value>,
    log: VecDeque<Value>,
}

impl ServiceStatus {
    fn record(&mut self, operation: &str, code: &str, elapsed: Duration) {
        if self.log.len() >= 40 {
            self.log.pop_front();
        }
        let timestamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
        self.log.push_back(json!({"time": timestamp, "op": operation, "code": code,
                                  "elapsed_ms": elapsed.as_millis() as u64}));
    }
}

fn failure(code: &str, message: &str, retryable: bool) -> Value {
    json!({"ok": false, "error": code, "code": code, "message": message, "retryable": retryable})
}

fn diagnostic_code(response: &Value) -> &str {
    response["code"].as_str().or_else(|| response["error"].as_str())
        .filter(|code| !code.is_empty() && code.bytes().all(|byte| byte.is_ascii_lowercase() || byte == b'_'))
        .unwrap_or("request_error")
}

fn safe_to_replay(request: &Value) -> bool {
    let operation = request["op"].as_str().unwrap_or_default();
    matches!(operation, "workspace" | "settings_get" | "list_tasks" | "snapshot" | "events"
        | "provider_list" | "list_extensions" | "list_memory" | "tool_catalog" | "automation"
        | "project_files" | "project_file" | "context_search" | "read_project_file"
        | "runtime_info" | "search_get" | "budget_get" | "rollback_preview")
        || operation == "submit" && request["request_id"].as_str().is_some_and(|id| !id.is_empty())
}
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

#[cfg(test)]
mod transport_tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn waits_for_ready_and_reconnects_after_a_dropped_read() {
        check_reconnect("snapshot", 2, true);
    }

    #[test]
    fn does_not_repeat_a_mutation_after_a_lost_reply() {
        check_reconnect("new_task", 1, false);
    }

    #[test]
    fn bridge_error_text_is_not_used_as_a_log_code() {
        assert_eq!(diagnostic_code(&json!({"error": "Denied: C:/private/file"})), "request_error");
        assert_eq!(diagnostic_code(&json!({"error": "database_busy"})), "database_busy");
    }

    fn check_reconnect(operation: &'static str, attempts: usize, succeeds: bool) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let address = listener.local_addr().unwrap();
        let status = Arc::new((Mutex::new(ServiceStatus::default()), Condvar::new()));
        let endpoint = Arc::clone(&status);
        let server = thread::spawn(move || {
            thread::sleep(Duration::from_millis(40));
            endpoint.0.lock().unwrap().address = Some(address);
            endpoint.1.notify_all();
            for index in 0..attempts {
                let (socket, _) = listener.accept().unwrap();
                socket.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
                let mut reader = BufReader::new(socket);
                assert_eq!(Sidecar::read_frame(&mut reader).unwrap()["op"], "auth");
                writeln!(reader.get_mut(), "{{\"ok\":true}}").unwrap();
                assert_eq!(Sidecar::read_frame(&mut reader).unwrap()["op"], operation);
                if index > 0 {
                    writeln!(reader.get_mut(), "{{\"ok\":true}}").unwrap();
                }
            }
        });
        let service = Sidecar {
            status, token: "test".into(), stop: Mutex::new(None), supervisor: Mutex::new(None),
            streams: Mutex::default(), picked_projects: Mutex::default(),
        };
        let response = service.request("main", json!({"op": operation})).unwrap();
        assert_eq!(response["ok"], succeeds);
        if !succeeds {
            assert_eq!(response["code"], "result_unknown");
        }
        server.join().unwrap();
    }
}

struct Sidecar {
    status: Arc<(Mutex<ServiceStatus>, Condvar)>,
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

        let status = Arc::new((Mutex::new(ServiceStatus::default()), Condvar::new()));
        let (stop, shutdown) = mpsc::channel();
        let endpoint = Arc::clone(&status);
        let heartbeat_token = token.clone();
        let supervisor = thread::spawn(move || {
            let mut delay = Duration::from_millis(250);
            loop {
                let began = Instant::now();
                match Self::launch(&mut command, &shutdown) {
                    Ok((address, mut process)) => {
                        {
                            let mut state = endpoint.0.lock().unwrap();
                            state.address = Some(address);
                            state.error = None;
                            state.record("startup", "ready", began.elapsed());
                        }
                        endpoint.1.notify_all();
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
                        {
                            let mut state = endpoint.0.lock().unwrap();
                            state.address = None;
                            state.record("heartbeat", "connection_lost", began.elapsed());
                        }
                        endpoint.1.notify_all();
                        drop(process);
                        if !matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) {
                            return;
                        }
                    }
                    Err(error) => {
                        let mut state = endpoint.0.lock().unwrap();
                        state.record("startup", error["code"].as_str().unwrap_or("startup_failed"), began.elapsed());
                        state.error = Some(error);
                        endpoint.1.notify_all();
                    }
                }
                if !matches!(shutdown.recv_timeout(delay), Err(mpsc::RecvTimeoutError::Timeout)) {
                    return;
                }
                delay = (delay * 2).min(Duration::from_secs(8));
            }
        });
        Ok(Self {
            status,
            token,
            stop: Mutex::new(Some(stop)),
            supervisor: Mutex::new(Some(supervisor)),
            streams: Mutex::new(HashMap::new()),
            picked_projects: Mutex::new(HashMap::new()),
        })
    }

    fn launch(command: &mut Command, shutdown: &mpsc::Receiver<()>) -> Result<(SocketAddr, SidecarProcess), Value> {
        let child = command.spawn().map_err(|_| failure("python_launch_failed", "无法启动 Python，请检查内置运行时或开发环境", true))?;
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
                Ok(line) => break line.map_err(|_| failure("startup_io_error", "读取本地服务就绪信号失败", true))?,
                Err(mpsc::RecvTimeoutError::Timeout)
                    if Instant::now() < deadline && matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) => {}
                _ => return Err(failure("startup_timeout", "本地服务启动中断或超时", true)),
            }
        };
        let endpoint: Value = serde_json::from_str(&line).map_err(|_| {
            failure("startup_failed", "本地服务在就绪前退出，请检查 Python 环境和数据库", true)
        })?;
        if endpoint["status"] == "error" {
            return Err(failure(endpoint["code"].as_str().unwrap_or("startup_failed"),
                endpoint["message"].as_str().unwrap_or("本地服务启动失败"), true));
        }
        let port = endpoint["port"]
            .as_u64()
            .and_then(|port| u16::try_from(port).ok())
            .filter(|port| *port != 0 && endpoint["host"] == "127.0.0.1" && endpoint["status"] == "ready")
            .ok_or_else(|| failure("invalid_ready", "本地服务返回了无效的就绪信号", true))?;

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

    fn address(&self, deadline: Instant) -> Result<SocketAddr, Value> {
        let state = self.status.0.lock().unwrap();
        let (state, _) = self.status.1.wait_timeout_while(state,
            deadline.saturating_duration_since(Instant::now()), |state| state.address.is_none()
                && state.error.is_none()).unwrap();
        state.address.ok_or_else(|| state.error.clone().unwrap_or_else(||
            failure("service_not_ready", "本地服务尚未就绪", true)))
    }

    fn stream(&self, key: &(String, String), task: Option<u64>, last_seq: u64,
              channel: tauri::ipc::Channel<Value>) -> Result<(), String> {
        let result = (|| -> std::io::Result<()> {
            let address = self.address(Instant::now() + STARTUP_TIMEOUT)
                .map_err(|error| std::io::Error::other(error.to_string()))?;
            let mut reader = Self::connect(address, &self.token, IO_TIMEOUT)?;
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
            | "automation" | "automation_action" | "provider_list" | "provider_save" | "provider_delete"
            | "provider_discover" | "provider_activate" | "provider_test" | "create_project"
            | "update_project" | "delete_project" | "move_task" | "delete_task"
            | "rollback_preview" | "rollback_apply" | "context_search" | "branch"
            | "queue" | "steer" | "queue_next" | "read_project_file" => {}
            "search_get" | "search_save" | "search_test" | "budget_get" | "budget_save"
            | "settings_get" | "settings_save" | "runtime_info" | "open_storage" | "snapshot_cleanup" | "doctor" => {}
            "project_files" | "project_file" | "project_file_open" | "background_work_stop" => {}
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

        let began = Instant::now();
        let slow = matches!(operation, "test_model" | "test_mcp" | "provider_test" | "provider_discover"
            | "rollback_preview" | "rollback_apply" | "search_test" | "project_files" | "project_file" | "doctor");
        let overall = began + STARTUP_TIMEOUT + if slow {Duration::from_secs(120)} else {IO_TIMEOUT};
        let mut error = failure("service_not_ready", "本地服务尚未就绪", true);
        for attempt in 0..3 {
            let address = match self.address((began + STARTUP_TIMEOUT).min(overall)) {
                Ok(address) => address,
                Err(reason) => {error = reason; break;}
            };
            let timeout = overall.saturating_duration_since(Instant::now());
            if timeout.is_zero() {break;}
            let mut sent = false;
            let result = Self::connect(address, &self.token, timeout.min(Duration::from_secs(2)))
                .and_then(|mut reader| {
                    let timeout = overall.saturating_duration_since(Instant::now())
                        .min(if slow {Duration::from_secs(120)} else {IO_TIMEOUT});
                    if timeout.is_zero() {
                        return Err(std::io::ErrorKind::TimedOut.into());
                    }
                    reader.get_ref().set_read_timeout(Some(timeout))?;
                    reader.get_ref().set_write_timeout(Some(timeout))?;
                    sent = true;
                    Self::exchange(&mut reader, &request)
                });
            match result {
                Ok(response) if response["ok"] == true => return Ok(response),
                Ok(response) => {
                    error = response;
                    break;
                }
                Err(reason) => {
                    use std::io::ErrorKind::*;
                    let transient = matches!(reason.kind(), ConnectionRefused | ConnectionReset |
                        ConnectionAborted | BrokenPipe | UnexpectedEof | TimedOut | WouldBlock);
                    let retryable = transient && (!sent || safe_to_replay(&request));
                    error = if transient && sent && !retryable {
                        failure("result_unknown", "请求已发出但未收到回执，请先刷新并核对执行结果", false)
                    } else if matches!(reason.kind(), TimedOut | WouldBlock) {
                        failure("request_timeout", "本地服务请求超时", retryable)
                    } else if transient {
                        failure("connection_lost", "本地服务连接中断", retryable)
                    } else {
                        failure("transport_error", "本地服务认证或响应格式异常", false)
                    };
                    if !retryable || attempt == 2 || Instant::now() >= overall {break;}
                    thread::sleep(Duration::from_millis(100 + 100 * attempt));
                }
            }
        }
        self.status.0.lock().unwrap().record(operation, diagnostic_code(&error), began.elapsed());
        Ok(error)
    }
}

type DesktopState = Result<Sidecar, String>;

#[tauri::command]
async fn desktop_session_stream(window: tauri::WebviewWindow, task: Option<u64>, last_seq: u64,
                                stream_id: String, channel: tauri::ipc::Channel<Value>) -> Result<(), String> {
    window.state::<Notices>().viewing(window.label(), task);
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
        let submitted = (request["op"] == "submit").then(|| request["task"].as_u64()).flatten();
        let notifications_disabled = request["op"] == "settings_save"
            && request["key"] == "desktop_notifications" && request["value"] == false;
        let response = state.inner().as_ref().map_err(Clone::clone)?.request(window.label(), request)?;
        if response["ok"] == true && response["duplicate"] != true {
            if let Some(task) = submitted {
                window.state::<Notices>().submitted(window.label(), task);
            }
            if notifications_disabled {
                for workbench in window.app_handle().webview_windows().into_values() {
                    let _ = workbench.request_user_attention(None);
                }
            }
        }
        Ok(response)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn take_notification_target(window: tauri::WebviewWindow) -> Option<u64> {
    window.state::<Notices>().take_target(window.label())
}

#[tauri::command]
async fn desktop_service_ready(window: tauri::WebviewWindow) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state = window.state::<DesktopState>();
        match state.inner() {
            Ok(sidecar) => {
                let started = Instant::now();
                match sidecar.address(started + STARTUP_TIMEOUT) {
                    Ok(_) => json!({"ok": true}),
                    Err(error) => {
                        sidecar.status.0.lock().unwrap().record("startup_wait",
                            error["code"].as_str().unwrap_or("startup_failed"), started.elapsed());
                        error
                    }
                }
            }
            Err(_) => failure("host_start_failed", "无法初始化本地服务宿主", false),
        }
    }).await.map_err(|error| error.to_string())
}

#[tauri::command]
fn desktop_service_log(window: tauri::WebviewWindow) -> Value {
    let state = window.state::<DesktopState>();
    match state.inner() {
        Ok(sidecar) => json!(sidecar.status.0.lock().unwrap().log),
        Err(_) => json!([{"op": "startup", "code": "host_start_failed"}]),
    }
}

#[tauri::command]
fn show_prepared_window(window: tauri::WebviewWindow) -> Result<(), String> {
    if !window.is_visible().map_err(|error| error.to_string())? {
        window.show().map_err(|error| error.to_string())?;
        window.set_focus().map_err(|error| error.to_string())?;
    }
    Ok(())
}

#[tauri::command]
async fn save_diagnostics(window: tauri::WebviewWindow, contents: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        if let Some(path) = window.dialog().file().set_parent(&window)
            .set_title("导出诊断").set_file_name("liancode-diagnostics.json").blocking_save_file()
        {
            let path = path.into_path().map_err(|error| error.to_string())?;
            std::fs::write(path, contents).map_err(|error| error.to_string())?;
        }
        Ok(())
    }).await.map_err(|error| error.to_string())?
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
    use tauri_plugin_deep_link::DeepLinkExt;
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|_, _, _| {}))
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_notification::init());
    #[cfg(windows)]
    let builder = builder.plugin(tauri_plugin_frame::FramePluginBuilder::new()
        .auto_titlebar(true).titlebar_height(36).button_width(46).snap_overlay(true).build());
    builder
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            app.manage(Notices::new());
            app.manage(Sidecar::start(app));
            let handle = app.handle().clone();
            app.deep_link().on_open_url(move |event| {
                for url in event.urls() {
                    desktop_notifications::activate(&handle, url.as_str());
                }
            });
            #[cfg(not(windows))]
            {
                use tauri_plugin_notification::NotificationExt;
                let handle = app.handle().clone();
                app.notification().on_action(move |action| {
                    if let Some(target) = action.notification()
                        .and_then(|notice| notice.extra().get("target")).and_then(Value::as_str) {
                        desktop_notifications::activate(&handle, target);
                    }
                })?;
            }
            if let Ok(Some(urls)) = app.deep_link().get_current() {
                for url in urls {
                    desktop_notifications::activate(app.handle(), url.as_str());
                }
            }
            desktop_notifications::watch(app.handle().clone());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            desktop_request,
            desktop_service_ready,
            desktop_service_log,
            show_prepared_window,
            window_drag_threshold,
            begin_window_drag,
            snap_button_owner,
            desktop_session_stream,
            desktop_stop_stream,
            take_notification_target,
            pick_project,
            save_diagnostics,
            open_workbench_window
        ])
        .on_window_event(|window, event| {
            if matches!(event, WindowEvent::Focused(true)) {
                let _ = window.request_user_attention(None);
            }
            if matches!(event, WindowEvent::Destroyed) {
                window.state::<Notices>().destroyed(window.label());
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
                app.state::<Notices>().shutdown();
                if let Ok(sidecar) = app.state::<DesktopState>().inner().as_ref() {
                    sidecar.shutdown();
                }
            }
        });
}
