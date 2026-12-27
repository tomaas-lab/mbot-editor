//! Local Python dashboard process supervisor modeled after Shpigford/nurb.
//!
//! Starts `mbot_editor.dashboard` bound to a free loopback port, waits for its
//! atomic `serve.json` + `/api/health` readiness probe, and shuts it down
//! cleanly on application exit so the USB serial port is released immediately.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::env::{Launcher, Paths};
use crate::provision;

const READY_TIMEOUT: Duration = Duration::from_secs(20);
const EXIT_GRACE: Duration = Duration::from_secs(3);
const TAIL_LINES: usize = 80;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ServeInfo {
    pub url: String,
    pub port: u16,
    pub pid: u32,
    pub app: u32,
    pub version: String,
}

struct Running {
    child: Child,
    info: ServeInfo,
}

pub struct Supervisor {
    paths: Paths,
    launcher: Launcher,
    running: Mutex<Option<Running>>,
    tail: Arc<Mutex<VecDeque<String>>>,
}

impl Supervisor {
    pub fn new(paths: Paths, launcher: Launcher) -> Self {
        Self {
            paths,
            launcher,
            running: Mutex::new(None),
            tail: Arc::new(Mutex::new(VecDeque::with_capacity(TAIL_LINES))),
        }
    }

    pub fn boot<F>(&self, mut emit: F) -> Result<ServeInfo, String>
    where
        F: FnMut(&str, Option<&str>),
    {
        {
            let mut guard = self.running.lock().unwrap();
            if let Some(current) = guard.as_mut() {
                if current.child.try_wait().ok().flatten().is_none()
                    && probe_health(current.info.port, current.info.pid)
                {
                    return Ok(current.info.clone());
                }
                let _ = stop_child(&mut current.child);
                *guard = None;
            }
        }

        std::fs::create_dir_all(&self.paths.data_dir)
            .map_err(|err| format!("Failed to create data directory: {err}"))?;
        std::fs::create_dir_all(&self.paths.runtime_dir)
            .map_err(|err| format!("Failed to create runtime directory: {err}"))?;

        let mut command = match &self.launcher {
            Launcher::Dev { engine_dir } => {
                emit("Starting local dev engine via uv...", None);
                let mut cmd = Command::new("uv");
                cmd.args([
                    "run",
                    "--project",
                    engine_dir.to_string_lossy().as_ref(),
                    "python",
                    "-m",
                    "mbot_editor.dashboard",
                ]);
                cmd
            }
            Launcher::Release {
                uv_bin,
                resources_dir,
            } => {
                let python = provision::ensure_provisioned(
                    &self.paths,
                    uv_bin,
                    resources_dir,
                    &mut emit,
                )?;
                emit("Starting local USB dashboard...", None);
                let mut cmd = Command::new(python);
                cmd.args(["-m", "mbot_editor.dashboard"]);
                cmd
            }
        };

        let _ = std::fs::remove_file(&self.paths.serve_file);
        let app_pid = std::process::id();
        crate::env::clean_child_env(&mut command);
        command
            .args([
                "--http-port",
                "0",
                "--serve-file",
                self.paths.serve_file.to_string_lossy().as_ref(),
                "--app-pid",
                &app_pid.to_string(),
            ])
            .env("MBOT_EDITOR_HOME", &self.paths.data_dir)
            .stdout(Stdio::null())
            .stderr(Stdio::piped());

        let mut child = command
            .spawn()
            .map_err(|err| format!("Failed to start mbot_editor.dashboard: {err}"))?;

        if let Some(stderr) = child.stderr.take() {
            let tail = Arc::clone(&self.tail);
            thread::spawn(move || {
                let reader = BufReader::new(stderr);
                for line in reader.lines().map_while(Result::ok) {
                    let mut buf = tail.lock().unwrap();
                    if buf.len() >= TAIL_LINES {
                        buf.pop_front();
                    }
                    buf.push_back(line);
                }
            });
        }

        let deadline = Instant::now() + READY_TIMEOUT;
        while Instant::now() < deadline {
            if let Ok(Some(status)) = child.try_wait() {
                let log = self.tail_summary();
                return Err(format!(
                    "Engine exited prematurely ({status}).\n{log}"
                ));
            }
            if let Some(info) = read_serve_file(&self.paths.serve_file) {
                if info.app == app_pid && probe_health(info.port, info.pid) {
                    let mut guard = self.running.lock().unwrap();
                    *guard = Some(Running {
                        child,
                        info: info.clone(),
                    });
                    return Ok(info);
                }
            }
            thread::sleep(Duration::from_millis(50));
        }

        let _ = stop_child(&mut child);
        let log = self.tail_summary();
        Err(format!(
            "Timed out waiting for local dashboard on loopback.\n{log}"
        ))
    }

    pub fn current_port(&self) -> Option<u16> {
        self.running
            .lock()
            .unwrap()
            .as_ref()
            .map(|running| running.info.port)
    }

    pub fn is_usb_busy(&self) -> bool {
        let info = {
            let guard = self.running.lock().unwrap();
            guard.as_ref().map(|running| (running.info.port, running.info.pid))
        };
        info.and_then(|(port, pid)| fetch_health(port, pid))
            .is_some_and(|health| health.busy)
    }

    pub fn wait_until_idle(&self, timeout: Duration) {
        let deadline = Instant::now() + timeout;
        while self.is_usb_busy() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(100));
        }
    }

    pub fn shutdown(&self) {
        let mut guard = self.running.lock().unwrap();
        if let Some(mut running) = guard.take() {
            let _ = stop_child(&mut running.child);
        }
        let _ = std::fs::remove_file(&self.paths.serve_file);
    }

    fn tail_summary(&self) -> String {
        let buf = self.tail.lock().unwrap();
        buf.iter().cloned().collect::<Vec<_>>().join("\n")
    }
}

impl Drop for Supervisor {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn read_serve_file(path: &Path) -> Option<ServeInfo> {
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct HealthStatus {
    busy: bool,
}

fn probe_health(port: u16, expected_pid: u32) -> bool {
    fetch_health(port, expected_pid).is_some()
}

fn fetch_health(port: u16, expected_pid: u32) -> Option<HealthStatus> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(400)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let request = format!(
        "GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = String::new();
    stream.read_to_string(&mut response).ok()?;
    parse_health_response(&response, expected_pid)
}

fn parse_health_response(response: &str, expected_pid: u32) -> Option<HealthStatus> {
    let (head, body) = response.split_once("\r\n\r\n")?;
    if !head.starts_with("HTTP/1.0 200") && !head.starts_with("HTTP/1.1 200") {
        return None;
    }
    let value = serde_json::from_str::<serde_json::Value>(body).ok()?;
    let ok = value.get("status").and_then(|v| v.as_str()) == Some("ok")
        && value.get("pid").and_then(|v| v.as_u64()) == Some(u64::from(expected_pid));
    ok.then(|| HealthStatus {
        busy: value
            .get("busy")
            .and_then(|v| v.as_bool())
            .unwrap_or(false),
    })
}

fn stop_child(child: &mut Child) -> std::io::Result<()> {
    if child.try_wait()?.is_some() {
        return Ok(());
    }
    #[cfg(unix)]
    unsafe {
        libc::kill(child.id() as libc::pid_t, libc::SIGTERM);
    }
    let deadline = Instant::now() + EXIT_GRACE;
    while Instant::now() < deadline {
        if child.try_wait()?.is_some() {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(40));
    }
    let _ = child.kill();
    let _ = child.wait();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_valid_health_response() {
        let ok = "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\",\"pid\":4242,\"port\":8765}";
        assert_eq!(parse_health_response(ok, 4242), Some(HealthStatus { busy: false }));
        assert_eq!(parse_health_response(ok, 9999), None);
        let busy = "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\",\"pid\":4242,\"port\":8765,\"busy\":true}";
        assert_eq!(parse_health_response(busy, 4242), Some(HealthStatus { busy: true }));
        let fail = "HTTP/1.0 503 Service Unavailable\r\n\r\n{}";
        assert_eq!(parse_health_response(fail, 4242), None);
    }

    #[test]
    fn deserializes_serve_info() {
        let json = r#"{"url":"http://127.0.0.1:8765/","port":8765,"pid":123,"app":456,"version":"0.1.0"}"#;
        let info: ServeInfo = serde_json::from_str(json).unwrap();
        assert_eq!(info.port, 8765);
        assert_eq!(info.version, "0.1.0");
    }
}
