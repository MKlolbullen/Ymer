//! Ymer client apps.
//!
//! - Desktop (Windows, macOS, Linux): one window that opens the Ymer server the user
//!   picks. The bundled page (desktop/src/index.html) asks for the server address and
//!   remembers it; later launches go straight to the server. Server > Change Server
//!   goes back to that page. The server's pages get no access to Tauri commands.
//!   Links that open a new tab or window (attachments, file cells, previews) go to
//!   the user's web browser.
//! - Phones (iOS, Android): the app bundles Ymer's web app and runs a local relay
//!   (the `ymer-relay` crate) that serves it and forwards /api, /collab and
//!   /ymer-files to the chosen server, so the app starts and edits offline.

#[cfg(desktop)]
mod desktop {
    use std::sync::{Mutex, PoisonError};
    use std::time::{Duration, Instant};

    use tauri::menu::{Menu, MenuItem, Submenu};
    use tauri::webview::NewWindowResponse;
    use tauri::{Manager, Runtime, Url, WebviewWindowBuilder};

    /// Where Tauri serves the bundled page on each platform.
    fn picker_url() -> Url {
        let base = if cfg!(windows) {
            "http://tauri.localhost/"
        } else {
            "tauri://localhost/"
        };
        Url::parse(&format!("{base}index.html?change=1")).expect("valid URL")
    }

    /// The app has one window. Without a handler the web view drops links with
    /// target="_blank" and window.open (Linux, macOS) or opens a bare popup
    /// (Windows), so attachments could not be opened at all. Web addresses go to the
    /// default browser; anything else (blob:, data:, file:, other schemes) is refused.
    fn open_in_browser<R: Runtime>(url: Url) -> NewWindowResponse<R> {
        if matches!(url.scheme(), "http" | "https") {
            if opened_just_now() {
                eprintln!("Not opening a link to {}: another was opened less than a second ago", for_log(&url));
            } else {
                // The launcher can take a moment; keep it off the window's event loop.
                std::thread::spawn(move || {
                    if let Err(e) = launch_browser(url.as_str()) {
                        eprintln!("{}", failure_for_log(&url, &e));
                    }
                });
            }
        }
        NewWindowResponse::Deny
    }

    /// What the app's output, which ends up in the session log, says about a link:
    /// only the server it points to. A link to a stored file carries its signature
    /// in the query, a public share or customer portal link its token in the path,
    /// and whoever reads either there can open it.
    fn for_log(url: &Url) -> String {
        url.origin().ascii_serialization()
    }

    /// When a launcher ran and failed, the error names the command it ran, with the
    /// whole link in it. The link is written there as Rust prints a command, with
    /// some characters escaped, so it cannot be found in that text and cut out.
    /// Only the system's own words ("No such file or directory" when no launcher
    /// is installed) are repeated.
    fn failure_for_log(url: &Url, error: &std::io::Error) -> String {
        let why = match error.raw_os_error() {
            Some(_) => error.to_string(),
            None => "the launcher failed".to_string(),
        };
        format!("Could not open a link to {} in the browser: {why}", for_log(url))
    }

    /// One link a second. Not every web view wants a click before window.open
    /// (WebView2 on Windows passes every request on), so a page in the window, or an
    /// app preview framed in one, could otherwise fill the browser with tabs. The
    /// price: a second link clicked within the second is not opened either.
    fn opened_just_now() -> bool {
        static LAST_OPENED: Mutex<Option<Instant>> = Mutex::new(None);
        let mut last = LAST_OPENED.lock().unwrap_or_else(PoisonError::into_inner);
        let now = Instant::now();
        if last.is_some_and(|at| now.duration_since(at) < Duration::from_secs(1)) {
            return true;
        }
        *last = Some(now);
        false
    }

    fn launch_browser(url: &str) -> std::io::Result<()> {
        #[cfg(target_os = "linux")]
        if let Some(appdir) = std::env::var("APPDIR").ok().filter(|dir| dir.trim_end_matches('/').starts_with('/')) {
            return appimage::launch_browser(url, &appdir);
        }
        open::that_detached(url)
    }

    /// The AppImage starts the app through AppRun, which puts the image first in
    /// LD_LIBRARY_PATH and PATH, points GTK, GIO, GSettings, gdk-pixbuf, GStreamer,
    /// Qt, Python and Perl at the image (GTK_PATH, GIO_MODULE_DIR, XDG_DATA_DIRS,
    /// PYTHONHOME and more), forces GTK_THEME and moves to a folder in the image. A
    /// browser started like that would load the image's libraries, built for another
    /// system, and keep paths into a mount that goes away when Ymer quits. The
    /// browser gets the environment and folder Ymer was started with instead.
    #[cfg(target_os = "linux")]
    mod appimage {
        use std::io;
        use std::os::unix::process::CommandExt;
        use std::path::Path;
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};

        /// How long a launcher is watched for a failure, as in open::that_detached.
        const WATCHED_FOR: Duration = Duration::from_millis(250);

        /// What to change in the app's environment for a program outside the image:
        /// (name, new value), where no value means the variable is removed.
        pub(super) fn host_environment(
            appdir: &str,
            vars: impl IntoIterator<Item = (String, String)>,
        ) -> Vec<(String, Option<String>)> {
            let appdir = appdir.trim_end_matches('/');
            let inside = |path: &str| {
                path.strip_prefix(appdir).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
            };
            // AppRun's GTK step puts these two entries in front of the value it found.
            let added_data_dirs = format!("{appdir}/usr/share:/usr/share:");
            let mut changes = Vec::new();
            for (name, value) in vars {
                // Set by the AppImage runtime and AppRun for the app alone.
                if matches!(name.as_str(), "APPIMAGE" | "APPDIR" | "ARGV0" | "OWD" | "GTK_THEME") {
                    changes.push((name, None));
                    continue;
                }
                let mut rest = value.clone();
                if name == "XDG_DATA_DIRS" {
                    rest = rest.replacen(&added_data_dirs, "", 1);
                }
                // Anything else that points into the image: drop those entries.
                let kept = rest.split(':').filter(|entry| !inside(entry)).collect::<Vec<_>>().join(":");
                if kept != value {
                    changes.push((name, Some(kept).filter(|kept| !kept.is_empty())));
                }
            }
            changes
        }

        /// What open::that_detached does, with the environment put back first.
        pub(super) fn launch_browser(url: &str, appdir: &str) -> io::Result<()> {
            let vars = std::env::vars_os().filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)));
            let changes = host_environment(appdir, vars);
            // The AppImage runtime keeps the folder the user started Ymer in.
            let started_in = std::env::var_os("OWD").filter(|dir| Path::new(dir).is_dir());
            let launchers = open::commands(url).into_iter().map(|mut launcher| {
                for (name, value) in &changes {
                    match value {
                        Some(value) => launcher.env(name, value),
                        None => launcher.env_remove(name),
                    };
                }
                // Its own process group: Ctrl+C in the terminal that started Ymer
                // must not close the browser.
                launcher.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).process_group(0);
                launcher.current_dir(started_in.as_deref().unwrap_or("/".as_ref()));
                launcher
            });
            try_launchers(launchers, WATCHED_FOR)
        }

        /// Starts the launchers in turn until one takes the link, as
        /// open::that_detached does for the installed app. A launcher that is not
        /// installed, or that ends with a failure while it is watched, hands over to
        /// the next: a broken xdg-open must not hide a working `gio open`. One that
        /// is still running after that has the link.
        fn try_launchers(launchers: impl IntoIterator<Item = Command>, watched_for: Duration) -> io::Result<()> {
            let mut not_started = None;
            let mut failed = false;
            for mut launcher in launchers {
                let mut child = match launcher.spawn() {
                    Ok(child) => child,
                    Err(e) => {
                        not_started = Some(e);
                        continue;
                    }
                };
                let started = Instant::now();
                let ended = loop {
                    match child.try_wait()? {
                        Some(status) => break Some(status),
                        None if started.elapsed() >= watched_for => break None,
                        None => std::thread::sleep(Duration::from_millis(10)),
                    }
                };
                match ended {
                    Some(status) if status.success() => return Ok(()),
                    Some(status) => {
                        // Without the link: see for_log.
                        eprintln!("{} could not open the link: {status}", launcher.get_program().to_string_lossy());
                        failed = true;
                    }
                    None => {
                        // The launcher may live as long as the browser; this thread
                        // only waits so that it leaves no zombie.
                        let _ = child.wait();
                        return Ok(());
                    }
                }
            }
            // A launcher that ran and failed says more than a later one that is missing.
            Err(not_started.filter(|_| !failed).unwrap_or_else(|| io::Error::other("no launcher opened the link")))
        }

        #[cfg(test)]
        mod tests {
            use std::path::PathBuf;
            use std::process::Command;
            use std::time::Duration;

            use super::{host_environment, try_launchers};

            /// Longer than a stand-in launcher takes to fail, also on a busy machine.
            const WATCHED: Duration = Duration::from_secs(20);

            /// A stand-in launcher: a shell script instead of xdg-open.
            fn sh(script: &str) -> Command {
                let mut launcher = Command::new("sh");
                launcher.arg("-c").arg(script);
                launcher
            }
            fn not_installed() -> Command {
                Command::new("/nonexistent/ymer-test-launcher")
            }
            /// A file a stand-in launcher writes when it is run.
            fn marker(test: &str) -> PathBuf {
                let path = std::env::temp_dir().join(format!("ymer-desktop-test-{}-{test}", std::process::id()));
                let _ = std::fs::remove_file(&path);
                path
            }

            /// xdg-open installed but failing (exit 3: it found no browser) must not
            /// hide a working `gio open`.
            #[test]
            fn a_launcher_that_fails_hands_over_to_the_next() {
                let opened = marker("hands-over");
                let launchers =
                    [not_installed(), sh("exit 3"), sh(&format!(": > '{}'", opened.display())), sh("exit 4")];
                let result = try_launchers(launchers, WATCHED);
                let ran = opened.exists();
                let _ = std::fs::remove_file(&opened);
                assert!(result.is_ok(), "{result:?}");
                assert!(ran, "the launcher after the failing one was not tried");
            }

            /// A launcher may live as long as the browser it started. One that is
            /// still running after the watch has the link: no second tab, whatever
            /// it returns in the end.
            #[test]
            fn a_launcher_that_keeps_running_has_the_link() {
                let opened = marker("keeps-running");
                let launchers = [sh("sleep 1; exit 1"), sh(&format!(": > '{}'", opened.display()))];
                let result = try_launchers(launchers, Duration::from_millis(100));
                let ran = opened.exists();
                let _ = std::fs::remove_file(&opened);
                assert!(result.is_ok(), "{result:?}");
                assert!(!ran, "the link was handed to a second launcher");
            }

            #[test]
            fn no_launcher_left_is_an_error() {
                let error = try_launchers([not_installed()], WATCHED).unwrap_err();
                assert_eq!(error.kind(), std::io::ErrorKind::NotFound);
                // A launcher that ran and failed says more than one that is missing.
                let error = try_launchers([sh("exit 3"), not_installed()], WATCHED).unwrap_err();
                assert_eq!(error.raw_os_error(), None, "{error:?}");
                assert!(try_launchers([], WATCHED).is_err());
            }

            fn changes(appdir: &str, vars: &[(&str, &str)]) -> Vec<(String, Option<String>)> {
                host_environment(appdir, vars.iter().map(|(k, v)| (k.to_string(), v.to_string())))
            }
            fn removed(name: &str) -> (String, Option<String>) {
                (name.to_string(), None)
            }
            fn set(name: &str, value: &str) -> (String, Option<String>) {
                (name.to_string(), Some(value.to_string()))
            }

            /// The values are what the built AppImage gives the app: AppRun's GTK step
            /// first, then AppRun.wrapped in front of that.
            #[test]
            fn the_browser_gets_the_environment_from_before_apprun() {
                let got = changes(
                    "/img",
                    &[
                        ("APPIMAGE", "/home/u/Ymer.AppImage"),
                        ("APPDIR", "/img"),
                        ("ARGV0", "./Ymer.AppImage"),
                        ("OWD", "/home/u"),
                        ("GTK_THEME", "Adwaita:light"),
                        ("GTK_DATA_PREFIX", "/img"),
                        ("GTK_PATH", "/img//usr/lib/gtk-3.0"),
                        ("GIO_MODULE_DIR", "/img//usr/lib/gio/modules"),
                        ("GSETTINGS_SCHEMA_DIR", "/img/usr/share/glib-2.0/schemas/:/img//usr/share/glib-2.0/schemas"),
                        ("XDG_DATA_DIRS", "/img/usr/share/:/img/usr/share:/usr/share:/usr/local/share:/usr/share"),
                        ("LD_LIBRARY_PATH", "/img/usr/lib/:/img/usr/lib64/:/img/lib/:"),
                        ("PYTHONHOME", "/img/usr/"),
                        ("PATH", "/img/usr/bin/:/img/sbin/:/usr/local/bin:/usr/bin"),
                        ("PWD", "/img/usr"),
                        ("HOME", "/home/u"),
                        // Another folder whose name only starts the same is not the image.
                        ("OTHER", "/img2/usr"),
                    ],
                );
                assert_eq!(
                    got,
                    [
                        removed("APPIMAGE"),
                        removed("APPDIR"),
                        removed("ARGV0"),
                        removed("OWD"),
                        removed("GTK_THEME"),
                        removed("GTK_DATA_PREFIX"),
                        removed("GTK_PATH"),
                        removed("GIO_MODULE_DIR"),
                        removed("GSETTINGS_SCHEMA_DIR"),
                        set("XDG_DATA_DIRS", "/usr/local/share:/usr/share"),
                        removed("LD_LIBRARY_PATH"),
                        removed("PYTHONHOME"),
                        set("PATH", "/usr/local/bin:/usr/bin"),
                        removed("PWD"),
                    ]
                );
            }

            #[test]
            fn what_was_unset_is_unset_again_and_the_users_own_entries_stay() {
                let got = changes(
                    "/img/",
                    &[
                        // XDG_DATA_DIRS was not set when Ymer started.
                        ("XDG_DATA_DIRS", "/img/usr/share/:/img/usr/share:/usr/share:"),
                        ("LD_LIBRARY_PATH", "/img/usr/lib/:/img/lib/:/opt/lib"),
                    ],
                );
                assert_eq!(got, [removed("XDG_DATA_DIRS"), set("LD_LIBRARY_PATH", "/opt/lib")]);
            }
        }
    }

    /// The main window is built here rather than from tauri.conf.json ("create":
    /// false there) because only a window built in code can handle new-window requests.
    fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
        let config = app
            .config()
            .app
            .windows
            .iter()
            .find(|w| w.label == "main")
            .ok_or("tauri.conf.json has no main window")?
            .clone();
        WebviewWindowBuilder::from_config(app.handle(), &config)?
            .on_new_window(|url, _features| open_in_browser(url))
            .build()?;
        Ok(())
    }

    pub fn run() {
        tauri::Builder::default()
            .setup(setup)
            .menu(|app| {
                let menu = Menu::default(app)?;
                let change = MenuItem::with_id(app, "change-server", "Change Server…", true, None::<&str>)?;
                let reload = MenuItem::with_id(app, "reload", "Reload", true, Some("CmdOrCtrl+R"))?;
                let server = Submenu::with_items(app, "Server", true, &[&change, &reload])?;
                menu.append(&server)?;
                Ok(menu)
            })
            .on_menu_event(|app, event| {
                let Some(window) = app.get_webview_window("main") else { return };
                match event.id().as_ref() {
                    "change-server" => {
                        let _ = window.navigate(picker_url());
                    }
                    "reload" => {
                        let _ = window.eval("location.reload()");
                    }
                    _ => {}
                }
            })
            .run(tauri::generate_context!())
            .expect("error while running Ymer");
    }

    #[cfg(test)]
    mod tests {
        use super::{failure_for_log, for_log};
        use tauri::Url;

        const SIGNED: &str = "http://ymer.lan:8080/ymer-files/ws/1/report.pdf?X-Amz-Credential=key&X-Amz-Signature=5ec2e7#page=2";

        #[test]
        fn only_the_server_of_a_link_is_logged() {
            assert_eq!(for_log(&Url::parse(SIGNED).unwrap()), "http://ymer.lan:8080");
            let share = Url::parse("https://anna:secret@ymer.example.com/public/share-token?x=1").unwrap();
            assert_eq!(for_log(&share), "https://ymer.example.com");
        }

        /// What the `open` crate reports when a launcher ran and failed: the command
        /// as Rust prints it, link included.
        fn launcher_failed(url: &Url) -> std::io::Error {
            let mut launcher = std::process::Command::new("xdg-open");
            launcher.arg(url.as_str());
            std::io::Error::other(format!("Launcher {launcher:?} failed with ExitStatus(unix_wait_status(768))"))
        }

        #[test]
        fn a_logged_failure_does_not_repeat_the_link() {
            for link in [
                SIGNED,
                // Printed as part of a command a backslash is doubled, so the text
                // no longer holds the link as it is and a search for it finds nothing.
                "http://ymer.lan:8080/public/share-token-123?next=a\\b&X-Amz-Signature=5ec2e7",
            ] {
                let url = Url::parse(link).unwrap();
                let error = launcher_failed(&url);
                assert!(error.to_string().contains("X-Amz-Signature"));
                let line = failure_for_log(&url, &error);
                assert_eq!(line, "Could not open a link to http://ymer.lan:8080 in the browser: the launcher failed");
            }
        }

        /// "No launcher installed" is worth reading and has no link in it.
        #[test]
        fn a_logged_failure_keeps_the_systems_own_words() {
            let url = Url::parse(SIGNED).unwrap();
            let line = failure_for_log(&url, &std::io::Error::from_raw_os_error(2));
            assert_eq!(
                line,
                "Could not open a link to http://ymer.lan:8080 in the browser: No such file or directory (os error 2)"
            );
        }
    }
}

#[cfg(mobile)]
mod mobile {
    use std::sync::Arc;

    use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

    /// The web app bundled into the app (frontendDist in tauri.android/ios.conf.json).
    struct BundledAssets(AppHandle);

    impl ymer_relay::Assets for BundledAssets {
        fn get(&self, path: &str) -> Option<ymer_relay::Asset> {
            let asset = self.0.asset_resolver().get(path.to_string())?;
            Some(ymer_relay::Asset { bytes: asset.bytes, mime_type: asset.mime_type })
        }
    }

    fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
        let options = ymer_relay::Options {
            data_dir: app.path().app_data_dir()?,
            assets: Arc::new(BundledAssets(app.handle().clone())),
            app_version: app.package_info().version.to_string(),
        };
        let relay = tauri::async_runtime::block_on(async move {
            let listener = ymer_relay::bind(&ymer_relay::PORTS).await?;
            ymer_relay::start(listener, options)
        })?;
        WebviewWindowBuilder::new(app, "main", WebviewUrl::External(relay.start_url().parse()?)).build()?;
        Ok(())
    }

    pub fn run() {
        tauri::Builder::default()
            .setup(setup)
            .run(tauri::generate_context!())
            .expect("error while running Ymer");
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(desktop)]
    desktop::run();
    #[cfg(mobile)]
    mobile::run();
}
