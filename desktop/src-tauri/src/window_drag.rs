#[tauri::command]
pub fn window_drag_threshold() -> (i32, i32) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXDRAG, SM_CYDRAG};
        unsafe { (GetSystemMetrics(SM_CXDRAG), GetSystemMetrics(SM_CYDRAG)) }
    }
    #[cfg(not(windows))]
    (4, 4)
}

#[tauri::command]
pub async fn begin_window_drag(window: tauri::WebviewWindow) -> Result<(), String> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::{
            Input::KeyboardAndMouse::{GetKeyState, ReleaseCapture, VK_LBUTTON},
            WindowsAndMessaging::{SendMessageW, HTCAPTION, SC_MOVE, WM_SYSCOMMAND},
        };

        let handle = window.hwnd().map_err(|err| err.to_string())?.0 as isize;
        window.run_on_main_thread(move || unsafe {
            // Enter the system move loop only while the original drag is still held.
            if GetKeyState(VK_LBUTTON as i32) < 0 {
                ReleaseCapture();
                SendMessageW(handle as _, WM_SYSCOMMAND, (SC_MOVE | HTCAPTION) as usize, 0);
            }
        }).map_err(|err| err.to_string())
    }
    #[cfg(not(windows))]
    window.start_dragging().map_err(|err| err.to_string())
}

#[tauri::command]
pub fn snap_button_owner(window: tauri::WebviewWindow) -> bool {
    #[cfg(windows)]
    {
        use windows_sys::Win32::{
            Foundation::POINT,
            UI::WindowsAndMessaging::{GetAncestor, GetCursorPos, WindowFromPoint, GA_ROOT},
        };

        // Frame events are broadcast. Route the overlay click to the window under the pointer.
        let Ok(handle) = window.hwnd() else { return false };
        let mut cursor = POINT { x: 0, y: 0 };
        unsafe {
            GetCursorPos(&mut cursor) != 0
                && GetAncestor(WindowFromPoint(cursor), GA_ROOT) == handle.0 as _
        }
    }
    #[cfg(not(windows))]
    {
        let _ = window;
        false
    }
}
