use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct Paths {
    pub data_dir: PathBuf,
    pub runtime_dir: PathBuf,
    pub python_dir: PathBuf,
    pub venv_dir: PathBuf,
    pub serve_file: PathBuf,
}

impl Paths {
    pub fn resolve() -> Result<Self, String> {
        let data_dir = resolve_user_data_dir()?;
        let runtime_dir = data_dir.join("runtime");
        Ok(Self {
            python_dir: runtime_dir.join("python"),
            venv_dir: runtime_dir.join("venv"),
            serve_file: runtime_dir.join("serve.json"),
            runtime_dir,
            data_dir,
        })
    }

    pub fn venv_python(&self) -> PathBuf {
        self.venv_dir.join("bin").join("python")
    }

    pub fn receipt_file(&self) -> PathBuf {
        self.runtime_dir.join("provisioned.json")
    }
}

#[derive(Clone, Debug)]
pub enum Launcher {
    Dev {
        engine_dir: PathBuf,
    },
    Release {
        uv_bin: PathBuf,
        resources_dir: PathBuf,
    },
}

pub fn resolve_user_data_dir() -> Result<PathBuf, String> {
    if let Some(custom) = std::env::var_os("MBOT_EDITOR_HOME") {
        if !custom.is_empty() {
            return Ok(PathBuf::from(custom));
        }
    }
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .ok_or_else(|| "HOME environment variable is not set".to_string())?;

    if cfg!(target_os = "macos") {
        return Ok(home
            .join("Library")
            .join("Application Support")
            .join("mbot-editor"));
    }

    if let Some(xdg) = std::env::var_os("XDG_DATA_HOME") {
        if !xdg.is_empty() {
            return Ok(PathBuf::from(xdg).join("mbot-editor"));
        }
    }

    Ok(home.join(".local").join("share").join("mbot-editor"))
}

pub fn dev_engine_dir() -> Result<PathBuf, String> {
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let engine_dir = manifest_dir
        .join("..")
        .join("..")
        .join("..")
        .join("packages")
        .join("engine");
    engine_dir
        .canonicalize()
        .map_err(|err| format!("Unable to locate packages/engine for dev build: {err}"))
}

pub fn uv_sidecar_path() -> Result<PathBuf, String> {
    let exe = std::env::current_exe()
        .map_err(|err| format!("Unable to locate current executable: {err}"))?;
    let exe_dir = exe
        .parent()
        .ok_or_else(|| "Current executable has no parent directory".to_string())?;

    let direct = exe_dir.join("uv");
    if direct.is_file() {
        return Ok(direct);
    }

    // Fallback when running `cargo run` with staged target-suffixed sidecars.
    if let Ok(entries) = std::fs::read_dir(exe_dir) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            let text = name.to_string_lossy();
            if text.starts_with("uv-") && !text.ends_with(".json") && entry.path().is_file() {
                return Ok(entry.path());
            }
        }
    }

    Err(format!(
        "Bundled uv sidecar not found next to {}",
        exe.display()
    ))
}

pub fn resolve_resources_dir(base: &Path) -> PathBuf {
    let nested = base.join("resources");
    if nested.is_dir() {
        nested
    } else {
        base.to_path_buf()
    }
}

pub fn clean_child_env(cmd: &mut std::process::Command) {
    // Always isolate managed Python from host/AppImage Python overrides.
    for key in [
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
    ] {
        cmd.env_remove(key);
    }
    if std::env::var_os("APPIMAGE").is_some() {
        for key in [
            "LD_LIBRARY_PATH",
            "APPIMAGE",
            "APPDIR",
            "ARGV0",
            "OWD",
            "GI_TYPELIB_PATH",
            "GTK_PATH",
            "GSETTINGS_SCHEMA_DIR",
            "GST_PLUGIN_SYSTEM_PATH",
            "GST_PLUGIN_SYSTEM_PATH_1_0",
        ] {
            cmd.env_remove(key);
        }
    }
}

pub fn find_bundled_wheel(resources_dir: &Path) -> Result<PathBuf, String> {
    let entries = std::fs::read_dir(resources_dir)
        .map_err(|err| format!("Cannot read resources directory {}: {err}", resources_dir.display()))?;
    let mut wheels: Vec<PathBuf> = entries
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.file_name()
                .and_then(|n| n.to_str())
                .map(|name| name.starts_with("mbot_editor-") && name.ends_with(".whl"))
                .unwrap_or(false)
        })
        .collect();
    wheels.sort();
    wheels
        .pop()
        .ok_or_else(|| format!("No mbot_editor wheel found in {}", resources_dir.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_wheel_in_nested_and_flat_resources_dirs() {
        let dir = std::env::temp_dir().join(format!("mbot-env-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let nested = dir.join("resources");
        std::fs::create_dir_all(&nested).unwrap();
        let wheel = nested.join("mbot_editor-0.1.2-py3-none-any.whl");
        std::fs::write(&wheel, b"wheel").unwrap();

        let resolved = resolve_resources_dir(&dir);
        assert_eq!(resolved, nested);
        assert_eq!(find_bundled_wheel(&resolved).unwrap(), wheel);

        // Flat layout falls back to the base directory itself.
        let flat = dir.join("flat");
        std::fs::create_dir_all(&flat).unwrap();
        let flat_wheel = flat.join("mbot_editor-0.1.2-py3-none-any.whl");
        std::fs::write(&flat_wheel, b"wheel").unwrap();
        assert_eq!(resolve_resources_dir(&flat), flat);
        assert_eq!(find_bundled_wheel(&flat).unwrap(), flat_wheel);

        let _ = std::fs::remove_dir_all(&dir);
    }
}
