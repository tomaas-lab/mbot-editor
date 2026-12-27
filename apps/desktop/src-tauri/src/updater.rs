use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::{AppHandle, Url};
use tauri_plugin_updater::{Update, UpdaterExt};

const DEFAULT_RELEASES_URL: &str = "https://github.com/tomaas-lab/mbot-editor/releases";
const CHECK_TIMEOUT: Duration = Duration::from_secs(30);
const PROGRESS_BYTES: u64 = 64 * 1024;
const PROGRESS_INTERVAL: Duration = Duration::from_millis(100);

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum ManualReason {
    PackagedInstall,
    ReadOnlyLocation,
    DevBuild,
    NotConfigured,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InstallCapability {
    SelfUpdate,
    ManualOnly { reason: ManualReason },
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(
    tag = "status",
    rename_all = "camelCase",
    rename_all_fields = "camelCase"
)]
pub enum UpdateState {
    Idle,
    Checking,
    UpToDate {
        checked_at_ms: Option<u64>,
    },
    Available {
        version: String,
        notes: Option<String>,
        pub_date: Option<String>,
        release_url: String,
    },
    Downloading {
        version: String,
        downloaded: u64,
        total: Option<u64>,
    },
    Installing {
        version: String,
    },
    Error {
        message: String,
    },
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdaterSnapshot {
    pub current_version: String,
    pub can_install: bool,
    pub manual_reason: Option<ManualReason>,
    pub release_page_url: String,
    pub state: UpdateState,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UpdaterConfig {
    pub configured: bool,
    pub releases_base_url: String,
}

pub fn extract_updater_config(tauri_conf_json: &str) -> UpdaterConfig {
    let conf: serde_json::Value = serde_json::from_str(tauri_conf_json).unwrap_or_default();
    let has_pubkey = conf
        .pointer("/plugins/updater/pubkey")
        .and_then(|value| value.as_str())
        .is_some_and(|key| !key.is_empty() && !key.starts_with("REPLACE_WITH_"));
    let endpoint = conf
        .pointer("/plugins/updater/endpoints")
        .and_then(|value| value.as_array())
        .into_iter()
        .flatten()
        .filter_map(|value| value.as_str())
        .find(|raw| Url::parse(raw).is_ok_and(|url| url.scheme() == "https"));
    let releases_base_url = endpoint
        .and_then(|raw| raw.split_once("/releases/"))
        .map(|(repository, _)| format!("{repository}/releases"))
        .unwrap_or_else(|| DEFAULT_RELEASES_URL.to_string());
    UpdaterConfig {
        configured: has_pubkey && endpoint.is_some(),
        releases_base_url,
    }
}

pub fn is_allowed_dashboard_url(url: &Url, expected_port: Option<u16>) -> bool {
    expected_port.is_some()
        && url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port() == expected_port
}

pub fn release_url_for_version(releases_base: &str, version: &str) -> Option<String> {
    let clean = version.strip_prefix('v').unwrap_or(version);
    let valid = !clean.is_empty()
        && !clean.contains("..")
        && clean
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'));
    valid.then(|| format!("{releases_base}/tag/v{clean}"))
}

pub fn classify_install_capability(
    target_os: &str,
    is_debug: bool,
    configured: bool,
    appimage: Option<&Path>,
    current_exe: Option<&Path>,
    is_writable: impl Fn(&Path) -> bool,
) -> InstallCapability {
    let manual = |reason| InstallCapability::ManualOnly { reason };
    if !configured {
        return manual(ManualReason::NotConfigured);
    }
    if is_debug {
        return manual(ManualReason::DevBuild);
    }
    let bundle = match target_os {
        "linux" => match appimage {
            Some(path) => Some(path),
            None => return manual(ManualReason::PackagedInstall),
        },
        "macos" => current_exe.and_then(|exe| {
            exe.ancestors()
                .find(|path| path.extension().is_some_and(|ext| ext == "app"))
        }),
        _ => return manual(ManualReason::PackagedInstall),
    };
    // The updater replaces the bundle by renaming it, so its parent must be writable too.
    let replaceable = bundle
        .is_some_and(|path| is_writable(path) && path.parent().is_some_and(|dir| is_writable(dir)));
    if replaceable {
        InstallCapability::SelfUpdate
    } else {
        manual(ManualReason::ReadOnlyLocation)
    }
}

#[cfg(unix)]
pub fn is_writable(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;

    std::ffi::CString::new(path.as_os_str().as_bytes())
        .is_ok_and(|path| unsafe { libc::access(path.as_ptr(), libc::W_OK) } == 0)
}

#[cfg(not(unix))]
pub fn is_writable(_path: &Path) -> bool {
    false
}

#[derive(Default)]
struct DownloadProgress {
    downloaded: u64,
    reported: Option<(u64, Instant)>,
}

impl DownloadProgress {
    fn advance(&mut self, chunk: u64, total: Option<u64>, now: Instant) -> Option<u64> {
        self.downloaded += chunk;
        let due = match self.reported {
            None => true,
            Some((bytes, at)) => {
                self.downloaded - bytes >= PROGRESS_BYTES
                    || now.duration_since(at) >= PROGRESS_INTERVAL
                    || total == Some(self.downloaded)
            }
        };
        due.then(|| {
            self.reported = Some((self.downloaded, now));
            self.downloaded
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CheckTrigger {
    Startup,
    Manual,
}

enum Session {
    Idle,
    Checking,
    UpToDate {
        checked_at_ms: Option<u64>,
    },
    Available {
        version: String,
        notes: Option<String>,
        pub_date: Option<String>,
        release_url: String,
        update: Box<Update>,
    },
    Downloading {
        version: String,
        downloaded: u64,
        total: Option<u64>,
    },
    Installing {
        version: String,
    },
    Error {
        message: String,
    },
}

impl Session {
    fn to_state(&self) -> UpdateState {
        match self {
            Self::Idle => UpdateState::Idle,
            Self::Checking => UpdateState::Checking,
            Self::UpToDate { checked_at_ms } => UpdateState::UpToDate {
                checked_at_ms: *checked_at_ms,
            },
            Self::Available {
                version,
                notes,
                pub_date,
                release_url,
                ..
            } => UpdateState::Available {
                version: version.clone(),
                notes: notes.clone(),
                pub_date: pub_date.clone(),
                release_url: release_url.clone(),
            },
            Self::Downloading {
                version,
                downloaded,
                total,
            } => UpdateState::Downloading {
                version: version.clone(),
                downloaded: *downloaded,
                total: *total,
            },
            Self::Installing { version } => UpdateState::Installing {
                version: version.clone(),
            },
            Self::Error { message } => UpdateState::Error {
                message: message.clone(),
            },
        }
    }
}

pub struct UpdaterService {
    releases_base_url: String,
    capability: InstallCapability,
    current_version: String,
    session: Mutex<Session>,
}

impl UpdaterService {
    pub fn new(
        releases_base_url: String,
        capability: InstallCapability,
        current_version: String,
    ) -> Self {
        Self {
            releases_base_url,
            capability,
            current_version,
            session: Mutex::new(Session::Idle),
        }
    }

    pub fn snapshot(&self) -> UpdaterSnapshot {
        let manual_reason = match self.capability {
            InstallCapability::SelfUpdate => None,
            InstallCapability::ManualOnly { reason } => Some(reason),
        };
        UpdaterSnapshot {
            current_version: self.current_version.clone(),
            can_install: manual_reason.is_none(),
            manual_reason,
            release_page_url: self.release_page_url(None),
            state: self.session.lock().unwrap().to_state(),
        }
    }

    pub fn release_page_url(&self, version: Option<&str>) -> String {
        let base = &self.releases_base_url;
        version
            .and_then(|version| release_url_for_version(base, version))
            .unwrap_or_else(|| format!("{base}/latest"))
    }

    pub async fn check(&self, app: &AppHandle, trigger: CheckTrigger) -> UpdaterSnapshot {
        if self.begin_check(trigger) {
            let session = match fetch_update(app).await {
                Ok(Some(update)) => self.available(update),
                Ok(None) => Session::UpToDate {
                    checked_at_ms: now_millis(),
                },
                Err(_) if trigger == CheckTrigger::Startup => Session::Idle,
                Err(err) => Session::Error {
                    message: format!("Unable to check for updates: {err}"),
                },
            };
            *self.session.lock().unwrap() = session;
        }
        self.snapshot()
    }

    fn begin_check(&self, trigger: CheckTrigger) -> bool {
        if self.capability
            == (InstallCapability::ManualOnly {
                reason: ManualReason::NotConfigured,
            })
        {
            return false;
        }
        let mut session = self.session.lock().unwrap();
        let allowed = match *session {
            Session::Checking | Session::Downloading { .. } | Session::Installing { .. } => false,
            Session::Idle => true,
            _ => trigger == CheckTrigger::Manual,
        };
        if allowed {
            *session = Session::Checking;
        }
        allowed
    }

    fn available(&self, update: Update) -> Session {
        let version = update.version.clone();
        let notes = update.body.clone();
        let pub_date = update
            .raw_json
            .get("pub_date")
            .and_then(|value| value.as_str())
            .map(ToString::to_string);
        let release_url = self.release_page_url(Some(&version));
        Session::Available {
            version,
            notes,
            pub_date,
            release_url,
            update: Box::new(update),
        }
    }

    pub async fn install(&self, on_event: &Channel<UpdaterSnapshot>) -> Result<(), String> {
        let update = self.begin_install()?;
        let _ = on_event.send(self.snapshot());

        let publish = |next: Session| {
            *self.session.lock().unwrap() = next;
            let _ = on_event.send(self.snapshot());
        };
        let version = &update.version;
        let mut progress = DownloadProgress::default();
        update
            .download_and_install(
                |chunk, total| {
                    if let Some(downloaded) = progress.advance(chunk as u64, total, Instant::now())
                    {
                        publish(Session::Downloading {
                            version: version.clone(),
                            downloaded,
                            total,
                        });
                    }
                },
                || {
                    publish(Session::Installing {
                        version: version.clone(),
                    })
                },
            )
            .await
            .map_err(|err| {
                let message = format!("Unable to install the update: {err}");
                publish(Session::Error {
                    message: message.clone(),
                });
                message
            })
    }

    fn begin_install(&self) -> Result<Update, String> {
        if self.capability != InstallCapability::SelfUpdate {
            return Err(
                "This installation cannot update itself. Open the release page instead."
                    .to_string(),
            );
        }
        let mut session = self.session.lock().unwrap();
        if !matches!(*session, Session::Available { .. }) {
            return Err("No pending update available. Check for updates first.".to_string());
        }
        let prev = std::mem::replace(&mut *session, Session::Idle);
        let Session::Available {
            version, update, ..
        } = prev
        else {
            unreachable!();
        };
        *session = Session::Downloading {
            version,
            downloaded: 0,
            total: None,
        };
        Ok(*update)
    }
}

async fn fetch_update(app: &AppHandle) -> tauri_plugin_updater::Result<Option<Update>> {
    app.updater_builder()
        .timeout(CHECK_TIMEOUT)
        .build()?
        .check()
        .await
}

fn now_millis() -> Option<u64> {
    let elapsed = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
    u64::try_from(elapsed.as_millis()).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const BASE: &str = "https://github.com/example/robot/releases";

    fn conf(pubkey: &str, endpoint: &str) -> String {
        json!({"plugins": {"updater": {"pubkey": pubkey, "endpoints": [endpoint]}}}).to_string()
    }

    fn service(capability: InstallCapability) -> UpdaterService {
        UpdaterService::new(BASE.to_string(), capability, "0.1.3".to_string())
    }

    fn manual(reason: ManualReason) -> InstallCapability {
        InstallCapability::ManualOnly { reason }
    }

    #[test]
    fn shipped_configuration_enables_updates() {
        let config = extract_updater_config(include_str!("../tauri.conf.json"));
        assert!(config.configured);
        assert_eq!(config.releases_base_url, DEFAULT_RELEASES_URL);
    }

    #[test]
    fn configuration_needs_a_real_key_and_an_https_endpoint() {
        let endpoint = "https://github.com/example/robot/releases/download/latest/latest.json";
        let config = extract_updater_config(&conf("key", endpoint));
        assert!(config.configured);
        assert_eq!(config.releases_base_url, BASE);

        for (pubkey, endpoint) in [
            ("", endpoint),
            ("REPLACE_WITH_PUBLIC_KEY", endpoint),
            (
                "key",
                "http://github.com/example/robot/releases/latest.json",
            ),
            ("key", "not a url"),
            ("key", ""),
        ] {
            let config = extract_updater_config(&conf(pubkey, endpoint));
            assert!(!config.configured, "{pubkey:?} {endpoint:?}");
        }
        for text in ["{}", "not json"] {
            let config = extract_updater_config(text);
            assert!(!config.configured);
            assert_eq!(config.releases_base_url, DEFAULT_RELEASES_URL);
        }
    }

    #[test]
    fn dashboard_origin_requires_the_exact_supervisor_port() {
        let url = |raw: &str| Url::parse(raw).unwrap();
        assert!(is_allowed_dashboard_url(
            &url("http://127.0.0.1:43210/"),
            Some(43210)
        ));
        assert!(is_allowed_dashboard_url(
            &url("http://127.0.0.1:43210/#python"),
            Some(43210)
        ));
        for raw in [
            "http://127.0.0.1:43211/",
            "http://localhost:43210/",
            "https://127.0.0.1:43210/",
            "http://example.com:43210/",
        ] {
            assert!(!is_allowed_dashboard_url(&url(raw), Some(43210)), "{raw}");
        }
        assert!(!is_allowed_dashboard_url(
            &url("http://127.0.0.1:43210/"),
            None
        ));
    }

    #[test]
    fn release_urls_accept_only_plain_version_tags() {
        for version in ["0.2.0", "v0.2.0"] {
            assert_eq!(
                release_url_for_version(BASE, version).as_deref(),
                Some("https://github.com/example/robot/releases/tag/v0.2.0")
            );
        }
        assert_eq!(
            release_url_for_version(BASE, "1.0.0-rc.1").as_deref(),
            Some("https://github.com/example/robot/releases/tag/v1.0.0-rc.1")
        );
        for version in [
            "",
            "v",
            "..",
            "1..0",
            "1.0/../../evil",
            "1.0?x=1",
            "1.0#x",
            "1.0 ",
            "https://evil.example",
        ] {
            assert_eq!(release_url_for_version(BASE, version), None, "{version:?}");
        }
    }

    #[test]
    fn release_page_falls_back_to_the_latest_release() {
        let service = service(InstallCapability::SelfUpdate);
        let latest = format!("{BASE}/latest");
        assert_eq!(service.release_page_url(None), latest);
        assert_eq!(
            service.release_page_url(Some("https://evil.example")),
            latest
        );
        assert_eq!(
            service.release_page_url(Some("0.2.0")),
            format!("{BASE}/tag/v0.2.0")
        );
    }

    #[test]
    fn linux_self_updates_only_a_replaceable_appimage() {
        let classify = |appimage: Option<&str>, writable: &[&str]| {
            classify_install_capability(
                "linux",
                false,
                true,
                appimage.map(Path::new),
                Some(Path::new("/usr/bin/mbot-editor")),
                |path| writable.iter().any(|item| Path::new(item) == path),
            )
        };
        let portable = "/data/apps/mbot-editor.AppImage";
        assert_eq!(
            classify(Some(portable), &["/data/apps", portable]),
            InstallCapability::SelfUpdate
        );

        let read_only = manual(ManualReason::ReadOnlyLocation);
        assert_eq!(classify(Some(portable), &[portable]), read_only);
        assert_eq!(classify(Some(portable), &["/data/apps"]), read_only);
        assert_eq!(
            classify(Some("/opt/mbot-editor/mbot-editor.AppImage"), &[]),
            read_only
        );
        assert_eq!(
            classify(None, &["/usr/bin", "/usr/bin/mbot-editor"]),
            manual(ManualReason::PackagedInstall)
        );
    }

    #[test]
    fn macos_self_updates_only_a_replaceable_bundle() {
        let classify = |exe: &str, writable: &[&str]| {
            classify_install_capability("macos", false, true, None, Some(Path::new(exe)), |path| {
                writable.iter().any(|item| Path::new(item) == path)
            })
        };
        assert_eq!(
            classify(
                "/Applications/mBot Editor.app/Contents/MacOS/mbot-editor",
                &["/Applications", "/Applications/mBot Editor.app"],
            ),
            InstallCapability::SelfUpdate
        );

        let read_only = manual(ManualReason::ReadOnlyLocation);
        assert_eq!(
            classify(
                "/Volumes/mBot Editor/mBot Editor.app/Contents/MacOS/mbot-editor",
                &[],
            ),
            read_only
        );
        assert_eq!(
            classify(
                "/Applications/mBot Editor.app/Contents/MacOS/mbot-editor",
                &["/Applications/mBot Editor.app"],
            ),
            read_only
        );
        assert_eq!(
            classify("/usr/local/bin/mbot-editor", &["/usr/local/bin"]),
            read_only
        );
    }

    #[test]
    fn unconfigured_dev_and_unsupported_builds_stay_manual() {
        let classify = |target_os: &str, is_debug: bool, configured: bool| {
            let appimage = Some(Path::new("/data/mbot-editor.AppImage"));
            classify_install_capability(target_os, is_debug, configured, appimage, None, |_| true)
        };
        assert_eq!(
            classify("linux", false, false),
            manual(ManualReason::NotConfigured)
        );
        assert_eq!(
            classify("linux", true, false),
            manual(ManualReason::NotConfigured)
        );
        assert_eq!(
            classify("linux", true, true),
            manual(ManualReason::DevBuild)
        );
        assert_eq!(
            classify("windows", false, true),
            manual(ManualReason::PackagedInstall)
        );
    }

    #[test]
    fn write_access_follows_the_file_system() {
        let dir = std::env::temp_dir().join(format!("mbot-updater-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert!(is_writable(&dir));
        assert!(!is_writable(&dir.join("missing")));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn snapshots_serialize_to_the_dashboard_contract() {
        let mut snapshot = service(manual(ManualReason::ReadOnlyLocation)).snapshot();
        assert_eq!(
            serde_json::to_value(&snapshot).unwrap(),
            json!({
                "currentVersion": "0.1.3",
                "canInstall": false,
                "manualReason": "readOnlyLocation",
                "releasePageUrl": format!("{BASE}/latest"),
                "state": {"status": "idle"},
            })
        );

        snapshot = service(InstallCapability::SelfUpdate).snapshot();
        for (state, expected) in [
            (UpdateState::Checking, json!({"status": "checking"})),
            (
                UpdateState::UpToDate {
                    checked_at_ms: Some(1_700_000_000_000),
                },
                json!({"status": "upToDate", "checkedAtMs": 1_700_000_000_000_u64}),
            ),
            (
                UpdateState::Available {
                    version: "0.2.0".to_string(),
                    notes: None,
                    pub_date: Some("2026-01-02T03:04:05Z".to_string()),
                    release_url: format!("{BASE}/tag/v0.2.0"),
                },
                json!({
                    "status": "available",
                    "version": "0.2.0",
                    "notes": null,
                    "pubDate": "2026-01-02T03:04:05Z",
                    "releaseUrl": format!("{BASE}/tag/v0.2.0"),
                }),
            ),
            (
                UpdateState::Downloading {
                    version: "0.2.0".to_string(),
                    downloaded: 10,
                    total: Some(20),
                },
                json!({"status": "downloading", "version": "0.2.0", "downloaded": 10, "total": 20}),
            ),
            (
                UpdateState::Installing {
                    version: "0.2.0".to_string(),
                },
                json!({"status": "installing", "version": "0.2.0"}),
            ),
            (
                UpdateState::Error {
                    message: "offline".to_string(),
                },
                json!({"status": "error", "message": "offline"}),
            ),
        ] {
            snapshot.state = state;
            let value = serde_json::to_value(&snapshot).unwrap();
            assert_eq!(value["state"], expected);
            assert_eq!(value["canInstall"], true);
            assert_eq!(value["manualReason"], json!(null));
        }
    }

    #[test]
    fn checks_never_overlap_and_startup_checks_only_start_from_idle() {
        let start_from = |initial: Session, trigger: CheckTrigger| {
            let service = service(InstallCapability::SelfUpdate);
            *service.session.lock().unwrap() = initial;
            service.begin_check(trigger)
        };
        let version = || "0.2.0".to_string();
        for trigger in [CheckTrigger::Manual, CheckTrigger::Startup] {
            assert!(start_from(Session::Idle, trigger));
            assert!(!start_from(Session::Checking, trigger));
            assert!(!start_from(
                Session::Downloading {
                    version: version(),
                    downloaded: 0,
                    total: None
                },
                trigger
            ));
            assert!(!start_from(
                Session::Installing { version: version() },
                trigger
            ));
        }
        assert!(start_from(
            Session::UpToDate {
                checked_at_ms: None
            },
            CheckTrigger::Manual
        ));
        assert!(!start_from(
            Session::UpToDate {
                checked_at_ms: None
            },
            CheckTrigger::Startup
        ));

        let unconfigured = service(manual(ManualReason::NotConfigured));
        assert!(!unconfigured.begin_check(CheckTrigger::Manual));
        assert_eq!(unconfigured.snapshot().state, UpdateState::Idle);
    }

    #[test]
    fn install_needs_a_self_updatable_build_and_a_pending_update() {
        for capability in [
            manual(ManualReason::PackagedInstall),
            InstallCapability::SelfUpdate,
        ] {
            let service = service(capability);
            assert!(service.begin_install().is_err());
            assert_eq!(service.snapshot().state, UpdateState::Idle);
        }
    }

    #[test]
    fn progress_reports_first_chunk_then_throttles_until_complete() {
        let start = Instant::now();
        let total = Some(200_000);
        let mut progress = DownloadProgress::default();
        assert_eq!(progress.advance(1_000, total, start), Some(1_000));
        assert_eq!(progress.advance(1_000, total, start), None);
        assert_eq!(progress.advance(PROGRESS_BYTES, total, start), Some(67_536));
        assert_eq!(
            progress.advance(1, total, start + PROGRESS_INTERVAL),
            Some(67_537)
        );
        let later = start + PROGRESS_INTERVAL;
        assert_eq!(progress.advance(66_463, total, later), Some(134_000));
        assert_eq!(progress.advance(65_000, total, later), None);
        assert_eq!(progress.advance(1_000, total, later), Some(200_000));
    }
}
