//! First-launch runtime provisioning modeled after Shpigford/nurb.
//!
//! Release builds never depend on the host system's Python. On first launch,
//! the bundled `uv` sidecar downloads a managed CPython into the app's runtime
//! directory, creates a dedicated venv, and installs the bundled `mbot_editor`
//! wheel. Subsequent app updates with an unchanged Python version replace only
//! the wheel completely offline.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::env::{find_bundled_wheel, Paths};

pub const PYTHON_VERSION: &str = "3.13";
const WARMUP_IMPORT: &str = "import mbot_editor, mbot_editor.dashboard, mbot_editor.mblock";

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Receipt {
    pub python_version: String,
    pub wheel_sha256: String,
    pub lock_sha256: String,
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(path)
        .map_err(|err| format!("Failed to read {}: {err}", path.display()))?;
    let digest = Sha256::digest(&bytes);
    Ok(format!("{digest:x}"))
}

fn read_receipt(path: &Path) -> Option<Receipt> {
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

fn write_receipt_atomic(path: &Path, receipt: &Receipt) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|err| format!("Failed to create {}: {err}", parent.display()))?;
    }
    let tmp = path.with_extension("json.tmp");
    let json = serde_json::to_string_pretty(receipt)
        .map_err(|err| format!("Failed to serialize receipt: {err}"))?;
    std::fs::write(&tmp, format!("{json}\n"))
        .map_err(|err| format!("Failed to write {}: {err}", tmp.display()))?;
    std::fs::rename(&tmp, path)
        .map_err(|err| format!("Failed to finalize {}: {err}", path.display()))
}

fn run_checked(cmd: &mut Command, label: &str) -> Result<(), String> {
    crate::env::clean_child_env(cmd);
    let output = cmd
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|err| format!("{label}: failed to launch process: {err}"))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);
    let detail = if !stderr.trim().is_empty() {
        stderr.trim()
    } else {
        stdout.trim()
    };
    Err(format!("{label} failed ({}): {detail}", output.status))
}

fn check_python_health(venv_python: &Path) -> Result<(), String> {
    if !venv_python.is_file() {
        return Err(format!("Python binary missing at {}", venv_python.display()));
    }
    let mut cmd = Command::new(venv_python);
    crate::env::clean_child_env(&mut cmd);
    let output = cmd
        .args(["-c", WARMUP_IMPORT])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|err| format!("Failed to execute {}: {err}", venv_python.display()))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);
    let detail = if !stderr.trim().is_empty() {
        stderr.trim()
    } else {
        stdout.trim()
    };
    Err(format!(
        "Provisioned Python environment failed health check ({}): {detail}",
        output.status
    ))
}

fn python_is_healthy(venv_python: &Path) -> bool {
    check_python_health(venv_python).is_ok()
}

fn base_python_works(venv_python: &Path) -> bool {
    if !venv_python.is_file() {
        return false;
    }
    let mut cmd = Command::new(venv_python);
    crate::env::clean_child_env(&mut cmd);
    cmd.args(["-c", "import sys; assert sys.version_info >= (3, 11)"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

pub fn ensure_provisioned<F>(
    paths: &Paths,
    uv_bin: &Path,
    resources_dir: &Path,
    mut emit: F,
) -> Result<PathBuf, String>
where
    F: FnMut(&str, Option<&str>),
{
    std::fs::create_dir_all(&paths.runtime_dir)
        .map_err(|err| format!("Failed to create runtime directory: {err}"))?;

    let wheel_path = find_bundled_wheel(resources_dir)?;
    let lock_path = resources_dir.join("requirements.lock");
    let wheel_sha256 = sha256_file(&wheel_path)?;
    let lock_sha256 = if lock_path.is_file() {
        sha256_file(&lock_path)?
    } else {
        String::new()
    };

    let desired = Receipt {
        python_version: PYTHON_VERSION.to_string(),
        wheel_sha256,
        lock_sha256,
    };

    let venv_python = paths.venv_python();
    let existing = read_receipt(&paths.receipt_file());

    if existing.as_ref() == Some(&desired) && python_is_healthy(&venv_python) {
        return Ok(venv_python);
    }

    let need_venv = match &existing {
        Some(prev) => {
            prev.python_version != desired.python_version
                || prev.lock_sha256 != desired.lock_sha256
                || !base_python_works(&venv_python)
        }
        None => true,
    };

    if need_venv {
        emit(
            "Downloading managed Python runtime (first launch only)...",
            Some("Using bundled uv sidecar to install CPython 3.13."),
        );
        run_checked(
            Command::new(uv_bin)
                .args(["python", "install", PYTHON_VERSION])
                .env("UV_PYTHON_INSTALL_DIR", &paths.python_dir),
            "uv python install",
        )?;

        emit("Creating isolated Python environment...", None);
        if paths.venv_dir.exists() {
            let _ = std::fs::remove_dir_all(&paths.venv_dir);
        }
        run_checked(
            Command::new(uv_bin)
                .args([
                    "venv",
                    paths.venv_dir.to_string_lossy().as_ref(),
                    "--python",
                    PYTHON_VERSION,
                    "--python-preference",
                    "only-managed",
                    "--clear",
                ])
                .env("UV_PYTHON_INSTALL_DIR", &paths.python_dir),
            "uv venv",
        )?;
    }

    emit("Installing mBot Editor engine...", None);
    run_checked(
        Command::new(uv_bin)
            .args([
                "pip",
                "install",
                "--offline",
                "--no-deps",
                "--reinstall",
                "--python",
                venv_python.to_string_lossy().as_ref(),
                wheel_path.to_string_lossy().as_ref(),
            ])
            .env("UV_PYTHON_INSTALL_DIR", &paths.python_dir),
        "uv pip install wheel",
    )?;

    check_python_health(&venv_python)?;

    write_receipt_atomic(&paths.receipt_file(), &desired)?;
    Ok(venv_python)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn receipt_round_trip() {
        let dir = std::env::temp_dir().join(format!("mbot-prov-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let file = dir.join("provisioned.json");
        let receipt = Receipt {
            python_version: PYTHON_VERSION.to_string(),
            wheel_sha256: "abc123".to_string(),
            lock_sha256: "def456".to_string(),
        };
        write_receipt_atomic(&file, &receipt).unwrap();
        assert_eq!(read_receipt(&file), Some(receipt));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
