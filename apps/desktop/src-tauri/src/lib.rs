mod env;
mod provision;
mod supervisor;

use std::sync::Arc;

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::{Manager, RunEvent, State};

use crate::env::{dev_engine_dir, resolve_resources_dir, uv_sidecar_path, Launcher, Paths};
use crate::supervisor::{ServeInfo, Supervisor};

#[derive(Clone, Serialize)]
struct BootEvent {
    message: String,
    detail: Option<String>,
}

#[tauri::command]
async fn boot_engine(
    state: State<'_, Arc<Supervisor>>,
    on_event: Channel<BootEvent>,
) -> Result<ServeInfo, String> {
    let sup = Arc::clone(&state);
    tauri::async_runtime::spawn_blocking(move || {
        sup.boot(|message, detail| {
            let _ = on_event.send(BootEvent {
                message: message.to_string(),
                detail: detail.map(ToString::to_string),
            });
        })
    })
    .await
    .map_err(|err| format!("Boot task failed: {err}"))?
}

fn updater_configured() -> bool {
    let Ok(cfg) = serde_json::from_str::<serde_json::Value>(include_str!("../tauri.conf.json"))
    else {
        return false;
    };
    cfg.pointer("/plugins/updater/pubkey")
        .and_then(|v| v.as_str())
        .map(|key| !key.is_empty() && !key.starts_with("REPLACE_WITH_"))
        .unwrap_or(false)
}

pub fn run() {
    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_process::init());

    if updater_configured() {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }

    let app = builder
        .setup(|app| {
            let paths = Paths::resolve().map_err(|err| std::io::Error::other(err))?;
            let launcher = if cfg!(debug_assertions) {
                Launcher::Dev {
                    engine_dir: dev_engine_dir().map_err(|err| std::io::Error::other(err))?,
                }
            } else {
                let resource_root = app
                    .path()
                    .resource_dir()
                    .map_err(|err| std::io::Error::other(err.to_string()))?;
                Launcher::Release {
                    uv_bin: uv_sidecar_path().map_err(|err| std::io::Error::other(err))?,
                    resources_dir: resolve_resources_dir(&resource_root),
                }
            };
            app.manage(Arc::new(Supervisor::new(paths, launcher)));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![boot_engine])
        .build(tauri::generate_context!())
        .expect("error while building mBot Editor desktop application");

    app.run(|app_handle, event| {
        if matches!(event, RunEvent::Exit) {
            if let Some(supervisor) = app_handle.try_state::<Arc<Supervisor>>() {
                supervisor.shutdown();
            }
        }
    });
}
