//! The viewer component of igneous_md
//!
//! This binary launches the viewer, starting a server first if none is running. The server exits
//! when its last viewer disconnects.
use std::{
    env,
    error::Error,
    fs,
    net::{SocketAddr, TcpStream},
    path::PathBuf,
    process::{Command, ExitCode},
    thread::sleep,
    time::Duration,
};

use clap::{CommandFactory, Parser};
use igneous_md_viewer::{Address, Viewer};

fn main() -> ExitCode {
    let cli = Cli::parse();

    if let Some(shell) = cli.completions {
        clap_complete::generate(
            shell,
            &mut Cli::command(),
            Cli::command().get_name(),
            &mut std::io::stdout(),
        );
        return ExitCode::SUCCESS;
    }

    let path = cli
        .path
        .expect("Since --completions was not set this must be set.");

    let port = match cli.port {
        Some(port) => port,
        None => match discover_port() {
            Ok(port) => port,
            Err(_) => match spawn_server(cli.no_generate_config) {
                Ok(port) => port,
                Err(()) => return ExitCode::SUCCESS,
            },
        },
    };

    // The export uses a file URI, which requires an absolute path.
    let out: Option<String> = cli.out.as_deref().map(|out| {
        std::path::absolute(out)
            .unwrap_or_else(|_| PathBuf::from(out))
            .to_string_lossy()
            .into_owned()
    });

    let addr = Address::new(
        "localhost",
        port,
        cli.update_rate,
        cli.css.as_deref(),
        path.as_str(),
        out.as_deref(),
    );

    let viewer = Viewer::new(addr, out.is_some());

    viewer.start();

    viewer.exit_code()
}

const PORT_VAR: &str = "IGNEOUS_PORT";
const PORT_FILE: &str = "/tmp/igneous-md";

fn spawn_server(no_generate_config: bool) -> Result<u16, ()> {
    let bin = server_bin();
    // A leftover file must not be mistaken for the server we are about to start.
    // TODO: two viewers starting at once can both spawn a server; the loser is left running
    // with no clients. Coordinate the spawn (e.g. lock the port file).
    let _ = fs::remove_file(port_file());

    let generate_flag = if no_generate_config {
        "--generate-config=deny"
    } else {
        "--generate-config=auto"
    };

    let mut child = match Command::new(&bin)
        .args(["serve", "-e", generate_flag])
        .spawn()
    {
        Ok(child) => child,
        Err(e) => {
            eprintln!("ERROR: Failed to start {}: {e}", bin.display());
            return Err(());
        }
    };

    for _ in 0..50 {
        if let Ok(Some(status)) = child.try_wait() {
            eprintln!("ERROR: Server exited during startup: {status}");
            break;
        }

        if let Ok(port) = read_port() {
            return Ok(port);
        }

        sleep(Duration::from_millis(100));
    }

    let _ = child.kill();
    let _ = child.wait();
    let _ = fs::remove_file(port_file());

    eprintln!("ERROR: Failed to start a server.");
    Err(())
}

/// Path to the `igneous-md` binary that runs the server.
///
/// Prefers the sibling of this executable, which works for debug and release
/// builds as well as installed packages, and falls back to `PATH`.
fn server_bin() -> PathBuf {
    env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(|dir| dir.join("igneous-md")))
        .filter(|path| path.is_file())
        .unwrap_or_else(|| PathBuf::from("igneous-md"))
}

fn port_file() -> PathBuf {
    env::var_os("IGNEOUS_PORT_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(PORT_FILE))
}

/// Find a running server, ignoring a leftover port file from one that is gone.
fn discover_port() -> Result<u16, Box<dyn Error>> {
    if let Some(port) = env::var_os(PORT_VAR) {
        return Ok(port.to_string_lossy().parse()?);
    }

    let port = read_port()?;
    let addr = SocketAddr::from(([127, 0, 0, 1], port));

    // TODO: a server that is busy for longer than the timeout has its port file deleted here,
    // which starts a second server. Retry or probe over ws before deleting.
    if TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_err() {
        let _ = fs::remove_file(port_file());
        return Err("no server is listening on the port file's port".into());
    }

    Ok(port)
}

/// Read the port file. The server may be mid-write, so an unparsable file is retried by the caller.
fn read_port() -> Result<u16, Box<dyn Error>> {
    Ok(fs::read_to_string(port_file())?.trim().parse()?)
}

#[derive(Debug, Parser)]
/// Igneous-md viewer
///
/// Used to connect to an already running igneous-md server.
pub struct Cli {
    /// Path of the md file to view
    #[arg(required_unless_present = "completions")]
    pub path: Option<String>,
    /// Port of the server
    ///
    /// If none is supplied the viewer will attempt to read `/tmp/igneous-md` where the server
    /// writes it's port to on start.
    #[arg(short, long)]
    pub port: Option<u16>,
    /// Path to the initial css to use
    #[arg(short, long)]
    pub css: Option<String>,
    /// Generate shell completions
    #[arg(long)]
    pub completions: Option<clap_complete::Shell>,
    /// How often to check for updates (in ms)
    #[arg(short, long, default_value = "1000")]
    pub update_rate: u64,
    /// Path to output converted pdf file from md input file
    ///
    /// If given the viewer will exit after conversion
    #[arg(short, long)]
    pub out: Option<String>,
    /// Do not generate the config automatically when starting a server
    #[arg(long)]
    pub no_generate_config: bool,
}
