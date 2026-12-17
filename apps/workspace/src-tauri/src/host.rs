//! Hosts the full Cosmo Assistant on this computer, without Docker.
//!
//! On start the desktop app checks the Cosmo backend and the Cosmo Assistant web UI. Whatever is already running
//! (docker compose, run.ps1, another window) is reused; whatever is missing is started here, the same way run.ps1
//! starts it: the backend with the repository's Python (.venv) and the web UI with Next.js. The window shows the
//! progress, then opens the web UI. Processes started here belong to a Windows job object, so they stop when the app
//! stops (even if it crashes); anything that was already running is left alone.
//!
//! Settings (environment): COSMO_HOME (the repository folder; found automatically next to the app otherwise),
//! COSMO_BACKEND_PORT (8010), COSMO_WEB_PORT (3000), COSMO_BACKEND_SCRIPT (app.py).

use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager, Url, WebviewWindow};

pub struct Config {
    pub backend_port: u16,
    pub web_port: u16,
}

impl Config {
    pub fn from_env() -> Self {
        let port = |k: &str, d: u16| std::env::var(k).ok().and_then(|v| v.trim().parse().ok()).unwrap_or(d);
        Self { backend_port: port("COSMO_BACKEND_PORT", 8010), web_port: port("COSMO_WEB_PORT", 3000) }
    }
    /// The web UI's address. `localhost` (not 127.0.0.1) because Microsoft sign-in returns to localhost.
    pub fn web_origin(&self) -> String {
        format!("http://localhost:{}", self.web_port)
    }
}

/// What this app started, so it can stop exactly that and nothing else.
#[derive(Default)]
pub struct Hosted {
    children: Mutex<Vec<(Child, Option<ChildStdin>)>>,
    #[cfg(windows)]
    job: Mutex<Option<win32job::Job>>,
}

impl Hosted {
    fn adopt(&self, mut child: Child) {
        #[cfg(windows)]
        {
            let mut job = self.job.lock().unwrap();
            if job.is_none() {
                let mut limits = win32job::ExtendedLimitInfo::new();
                limits.limit_kill_on_job_close();
                *job = win32job::Job::create_with_limit_info(&mut limits).ok();
            }
            if let Some(job) = job.as_ref() {
                use std::os::windows::io::AsRawHandle;
                let _ = job.assign_process(child.as_raw_handle() as isize);
            }
        }
        let stdin = child.stdin.take(); // held open for the child's lifetime
        self.children.lock().unwrap().push((child, stdin));
    }

    /// Stop everything this app started (and their child processes).
    pub fn stop_all(&self) {
        #[cfg(windows)]
        drop(self.job.lock().unwrap().take()); // closing the job ends every process in it
        for (mut child, stdin) in self.children.lock().unwrap().drain(..) {
            drop(stdin);
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// True when something answers `path` on 127.0.0.1:`port` with a 2xx or 3xx status.
fn http_ok(port: u16, path: &str, timeout: Duration) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(800)) else { return false };
    let _ = s.set_read_timeout(Some(timeout));
    let _ = s.set_write_timeout(Some(Duration::from_secs(2)));
    if s.write_all(format!("GET {path} HTTP/1.0\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n").as_bytes()).is_err() {
        return false;
    }
    let mut head = [0u8; 16];
    let mut got = 0;
    while got < head.len() {
        match s.read(&mut head[got..]) {
            Ok(0) | Err(_) => break,
            Ok(n) => got += n,
        }
    }
    let line = String::from_utf8_lossy(&head[..got]);
    line.starts_with("HTTP/") && matches!(line.split_whitespace().nth(1).and_then(|c| c.chars().next()), Some('2' | '3'))
}

fn is_home(dir: &Path) -> bool {
    dir.join("backend").join("server.py").is_file() && dir.join("frontend").join("package.json").is_file()
}

/// The Cosmo repository folder: COSMO_HOME, or the nearest folder above the app or the working folder that holds it.
pub fn find_home() -> Option<PathBuf> {
    if let Ok(h) = std::env::var("COSMO_HOME") {
        let p = PathBuf::from(h);
        return is_home(&p).then_some(p);
    }
    let mut starts = vec![];
    if let Ok(exe) = std::env::current_exe() {
        starts.push(exe);
    }
    if let Ok(cwd) = std::env::current_dir() {
        starts.push(cwd);
    }
    starts.iter().flat_map(|s| s.ancestors()).find(|d| is_home(d)).map(Path::to_path_buf)
}

fn quiet(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: no console windows pop up
    }
    cmd
}

fn log_file(dir: &Path, name: &str) -> Result<(File, PathBuf), String> {
    fs::create_dir_all(dir).map_err(|e| format!("Couldn't create the log folder {}: {e}", dir.display()))?;
    let path = dir.join(name);
    let f = File::create(&path).map_err(|e| format!("Couldn't write {}: {e}", path.display()))?;
    Ok((f, path))
}

struct Screen<'a> {
    window: &'a WebviewWindow,
    steps: Vec<(String, String)>, // (label, state: waiting | working | done | reused | failed)
}

impl Screen<'_> {
    fn show(&self, error: Option<&str>) {
        let payload = serde_json::json!({ "steps": self.steps, "error": error });
        let _ = self.window.eval(&format!("window.cosmoHost && window.cosmoHost({payload})"));
    }
    fn set(&mut self, i: usize, state: &str) {
        self.steps[i].1 = state.into();
        self.show(None);
    }
}

/// Wait until `ready()`; fail early if the process we started has exited.
fn wait_for(screen: &Screen, hosted: &Hosted, pid: Option<u32>, limit: Duration, ready: impl Fn() -> bool) -> Result<(), String> {
    let end = Instant::now() + limit;
    while Instant::now() < end {
        if ready() {
            return Ok(());
        }
        if let Some(pid) = pid {
            let mut kids = hosted.children.lock().unwrap();
            if let Some((child, _)) = kids.iter_mut().find(|(c, _)| c.id() == pid) {
                if let Ok(Some(status)) = child.try_wait() {
                    return Err(format!("it stopped ({status})"));
                }
            }
        }
        screen.show(None); // repeat, in case the start page loaded after the last update
        std::thread::sleep(Duration::from_millis(500));
    }
    Err(format!("it did not answer within {} s", limit.as_secs()))
}

/// Bring up whatever is missing, then open the web UI in `window`. Runs on its own thread.
pub fn start(app: AppHandle, window: WebviewWindow) {
    let cfg = Config::from_env();
    let hosted = app.state::<Hosted>();
    let logs = app.path().app_log_dir().unwrap_or_else(|_| std::env::temp_dir().join("cosmo-assistant"));
    let mut screen = Screen {
        window: &window,
        steps: vec![
            (format!("Cosmo backend · port {}", cfg.backend_port), "waiting".into()),
            (format!("Cosmo Assistant web UI · port {}", cfg.web_port), "waiting".into()),
        ],
    };
    std::thread::sleep(Duration::from_millis(400)); // let the start page load
    let result = (|| -> Result<(), String> {
        let backend_up = || http_ok(cfg.backend_port, "/api/health", Duration::from_secs(5));
        let web_up = || http_ok(cfg.web_port, "/", Duration::from_secs(90)); // the first page may compile

        // 1. backend
        screen.set(0, "working");
        if backend_up() {
            screen.set(0, "reused");
        } else {
            let home = find_home().ok_or("Couldn't find the Cosmo folder (with backend/ and frontend/). Set COSMO_HOME to it.")?;
            let venv = home.join(".venv").join("Scripts").join("python.exe");
            let python = if venv.is_file() { venv.into_os_string() } else { "python".into() };
            let script = std::env::var("COSMO_BACKEND_SCRIPT").unwrap_or_else(|_| "app.py".into());
            let (log, log_path) = log_file(&logs, "backend.log")?;
            let child = quiet(Command::new(&python).arg(&script))
                .current_dir(&home)
                .env("PORT", cfg.backend_port.to_string())
                .env("HOST", "127.0.0.1")
                .env("FRONTEND_URL", cfg.web_origin())
                .env("PYTHONUNBUFFERED", "1")
                .stdin(Stdio::piped())
                .stdout(log.try_clone().map_err(|e| e.to_string())?)
                .stderr(log)
                .spawn()
                .map_err(|e| format!("Couldn't start the backend with {}: {e}", Path::new(&python).display()))?;
            let pid = child.id();
            hosted.adopt(child);
            wait_for(&screen, &hosted, Some(pid), Duration::from_secs(120), backend_up)
                .map_err(|e| format!("The backend didn't start: {e}. Details: {}", log_path.display()))?;
            screen.set(0, "done");
        }

        // 2. web UI
        screen.set(1, "working");
        if web_up() {
            screen.set(1, "reused");
        } else {
            let home = find_home().ok_or("Couldn't find the Cosmo folder (with backend/ and frontend/). Set COSMO_HOME to it.")?;
            let frontend = home.join("frontend");
            let next = frontend.join("node_modules").join("next").join("dist").join("bin").join("next");
            if !next.is_file() {
                return Err(format!("The web UI isn't installed yet: run `npm install` in {}.", frontend.display()));
            }
            let (log, log_path) = log_file(&logs, "web-ui.log")?;
            let child = quiet(Command::new("node").arg(&next).args(["dev", "-p", &cfg.web_port.to_string()]))
                .current_dir(&frontend)
                .env("BACKEND_INTERNAL_URL", format!("http://127.0.0.1:{}", cfg.backend_port))
                .env("NEXT_TELEMETRY_DISABLED", "1")
                .stdin(Stdio::piped())
                .stdout(log.try_clone().map_err(|e| e.to_string())?)
                .stderr(log)
                .spawn()
                .map_err(|e| format!("Couldn't start the web UI (is Node.js installed?): {e}"))?;
            let pid = child.id();
            hosted.adopt(child);
            wait_for(&screen, &hosted, Some(pid), Duration::from_secs(180), web_up)
                .map_err(|e| format!("The web UI didn't start: {e}. Details: {}", log_path.display()))?;
            screen.set(1, "done");
        }
        Ok(())
    })();

    match result {
        Ok(()) => {
            if let Ok(url) = Url::parse(&cfg.web_origin()) {
                let _ = window.navigate(url);
            }
        }
        Err(e) => {
            for s in screen.steps.iter_mut().filter(|s| s.1 == "working") {
                s.1 = "failed".into();
            }
            screen.show(Some(&e));
        }
    }
}

/// Runs in the web UI's page before its own scripts. Restores the session from the keychain once per window, and
/// mirrors sign-in and sign-out into the keychain. Only acts on the web UI's own origin.
pub fn session_bridge(cfg: &Config, saved: Option<String>) -> String {
    let origin = serde_json::to_string(&cfg.web_origin()).unwrap();
    let saved = saved.and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok()).unwrap_or(serde_json::Value::Null);
    format!(
        r#"(function () {{
  if (location.origin !== {origin} || !window.__TAURI_INTERNALS__) return;
  var saved = {saved};
  var call = function (cmd, args) {{ return window.__TAURI_INTERNALS__.invoke(cmd, args || {{}}).catch(function () {{}}); }};
  try {{
    if (!sessionStorage.getItem("cosmo-desktop-restored")) {{
      sessionStorage.setItem("cosmo-desktop-restored", "1");
      if (saved && saved.token && !localStorage.getItem("cosmo-token")) {{
        localStorage.setItem("cosmo-token", saved.token);
        if (saved.user) localStorage.setItem("cosmo-user", saved.user);
      }}
    }}
  }} catch (e) {{}}
  var setItem = Storage.prototype.setItem, removeItem = Storage.prototype.removeItem, timer = 0;
  var sync = function () {{
    clearTimeout(timer);
    timer = setTimeout(function () {{
      var token = localStorage.getItem("cosmo-token");
      if (token) call("web_session_set", {{ value: JSON.stringify({{ token: token, user: localStorage.getItem("cosmo-user") }}) }});
      else call("web_session_delete");
    }}, 50);
  }};
  Storage.prototype.setItem = function (k, v) {{
    setItem.call(this, k, v);
    if (this === localStorage && (k === "cosmo-token" || k === "cosmo-user")) sync();
  }};
  Storage.prototype.removeItem = function (k) {{
    removeItem.call(this, k);
    if (this === localStorage && k === "cosmo-token") sync();
  }};
}})();"#
    )
}
