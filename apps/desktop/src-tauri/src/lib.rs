mod env;
mod provision;
mod supervisor;
mod updater;

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::utils::{config::BundleType, platform::bundle_type};
use tauri::{AppHandle, Manager, RunEvent, State, Webview};
use tauri_plugin_opener::OpenerExt;

use crate::env::{dev_engine_dir, resolve_resources_dir, uv_sidecar_path, Launcher, Paths};
use crate::supervisor::{ServeInfo, Supervisor};
use crate::updater::{
    classify_install_capability, extract_updater_config, is_allowed_dashboard_url, is_writable,
    CheckTrigger, InstallCapability, UpdaterService, UpdaterSnapshot,
};

const STARTUP_CHECK_DELAY: Duration = Duration::from_secs(4);
const USB_IDLE_TIMEOUT: Duration = Duration::from_secs(30);

fn ensure_dashboard_origin(webview: &Webview, supervisor: &Supervisor) -> Result<(), String> {
    let url = webview
        .url()
        .map_err(|err| format!("Unable to verify webview origin: {err}"))?;
    if is_allowed_dashboard_url(&url, supervisor.current_port()) {
        Ok(())
    } else {
        Err("Updater commands are only available to the active local dashboard.".to_string())
    }
}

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

#[tauri::command]
fn get_updater_state(
    webview: Webview,
    supervisor: State<'_, Arc<Supervisor>>,
    state: State<'_, Arc<UpdaterService>>,
) -> Result<UpdaterSnapshot, String> {
    ensure_dashboard_origin(&webview, &supervisor)?;
    Ok(state.snapshot())
}

#[tauri::command]
async fn check_for_update(
    webview: Webview,
    app: AppHandle,
    supervisor: State<'_, Arc<Supervisor>>,
    state: State<'_, Arc<UpdaterService>>,
) -> Result<UpdaterSnapshot, String> {
    ensure_dashboard_origin(&webview, &supervisor)?;
    Ok(state.check(&app, CheckTrigger::Manual).await)
}

#[tauri::command]
async fn install_update(
    webview: Webview,
    app: AppHandle,
    updater_state: State<'_, Arc<UpdaterService>>,
    supervisor: State<'_, Arc<Supervisor>>,
    on_event: Channel<UpdaterSnapshot>,
) -> Result<(), String> {
    ensure_dashboard_origin(&webview, &supervisor)?;
    let sup = Arc::clone(&supervisor);
    let busy = tauri::async_runtime::spawn_blocking(move || sup.is_usb_busy())
        .await
        .map_err(|err| format!("Unable to check USB status: {err}"))?;
    if busy {
        return Err(
            "A USB operation is in progress. Wait for it to finish before installing the update."
                .to_string(),
        );
    }
    updater_state.install(&on_event).await?;
    let sup = Arc::clone(&supervisor);
    let _ = tauri::async_runtime::spawn_blocking(move || {
        sup.wait_until_idle(USB_IDLE_TIMEOUT);
        sup.shutdown();
    })
    .await;
    app.restart()
}

#[tauri::command]
fn open_release_page(
    webview: Webview,
    app: AppHandle,
    supervisor: State<'_, Arc<Supervisor>>,
    state: State<'_, Arc<UpdaterService>>,
    version: Option<String>,
) -> Result<(), String> {
    ensure_dashboard_origin(&webview, &supervisor)?;
    app.opener()
        .open_url(state.release_page_url(version.as_deref()), None::<&str>)
        .map_err(|err| format!("Unable to open the release page: {err}"))
}

fn install_capability(configured: bool) -> InstallCapability {
    // A .deb started from inside another AppImage inherits that app's APPIMAGE variable.
    let appimage = std::env::var_os("APPIMAGE")
        .filter(|_| !matches!(bundle_type(), Some(BundleType::Deb)));
    let current_exe = std::env::current_exe().ok();
    classify_install_capability(
        std::env::consts::OS,
        cfg!(debug_assertions),
        configured,
        appimage.as_deref().map(Path::new),
        current_exe.as_deref(),
        is_writable,
    )
}

pub fn run() {
    let updater_config = extract_updater_config(include_str!("../tauri.conf.json"));
    let configured = updater_config.configured;
    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_process::init());

    if configured {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }

    let app = builder
        .setup(move |app| {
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

            let updater = Arc::new(UpdaterService::new(
                updater_config.releases_base_url,
                install_capability(configured),
                app.package_info().version.to_string(),
            ));
            app.manage(Arc::clone(&updater));
            if configured && !cfg!(debug_assertions) {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(STARTUP_CHECK_DELAY);
                    tauri::async_runtime::block_on(updater.check(&handle, CheckTrigger::Startup));
                });
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            boot_engine,
            get_updater_state,
            check_for_update,
            install_update,
            open_release_page
        ])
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
