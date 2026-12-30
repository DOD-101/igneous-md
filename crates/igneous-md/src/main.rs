//! igneous-md | the simple and lightweight markdown viewer
//!
//! # Usage
//!
//! ```
//! igneous-md view path/to/file.md
//!
//! igneous-md convert path/to/file.md
//! ```
//! For more information see the usage docs.
//!
// TODO: update the usage above and the README; `view`/`convert` are gone and the viewer is a
// separate binary that has to be installed too.

use clap::{CommandFactory, Parser};
use simple_logger::SimpleLogger;
use std::{fs, io::Write, path::PathBuf};

mod cli;
mod client;
mod config;
mod convert;
mod errors;
mod handshake;
mod paths;
mod server;

use cli::{Action, Cli};
use errors::Error;

use crate::{config::Config, errors::AppResult};

#[tokio::main]
async fn main() -> AppResult {
    AppResult(run().await)
}

async fn run() -> Result<(), Error> {
    let cli = Cli::parse();

    SimpleLogger::new()
        .with_level(cli.log_level.to_level_filter())
        .init()
        .expect("Failed to init Logger.");

    match cli.command {
        Action::Serve {
            port,
            port_file,
            exit_after_last_client,
            generate_config,
        } => {
            let config = match Config::new_from_disk(cli.config.clone()) {
                Ok(config) => config,
                Err(e) => {
                    if generate_config.is_deny() || e.kind() != std::io::ErrorKind::NotFound {
                        return Err(Error::ConfigFromDiskFailed(e));
                    }

                    self::generate_config(cli.config.clone(), generate_config.is_prompt()).await?;
                    Config::new_from_disk(cli.config.clone())
                        .map_err(Error::ConfigFromDiskFailed)?
                }
            };

            let (handle, port) = server::Server::new(config, exit_after_last_client)
                .start(port)
                .await?;

            paths::attempt_write_port_file(port, &port_file);

            tokio::select! {
                r = tokio::signal::ctrl_c() => r.unwrap(),
                r = handle => r.unwrap(),
            }

            paths::attempt_delete_port_file(&port_file);

            Ok(())
        }
        Action::GenerateConfig { overwrite } => {
            if paths::css_dir(&cli.config).exists() && !overwrite {
                return Err(Error::ConfigDirExists);
            }

            generate_config(cli.config.clone(), false).await?;

            Ok(())
        }
        Action::Completions { shell } => {
            clap_complete::generate(
                shell,
                &mut Cli::command(),
                Cli::command().get_name(),
                &mut std::io::stdout(),
            );

            Ok(())
        }
    }
}

/// Generate the default config on disk, asking for confirmation first when `ask` is set.
async fn generate_config(config_dir: PathBuf, ask: bool) -> Result<(), Error> {
    if ask && !prompt_config_generation("Config not found on disk. Generate it now?") {
        return Err(Error::ConfigFromDiskFailed(std::io::Error::new(
            std::io::ErrorKind::NotFound,
            "config not found on disk",
        )));
    }

    fs::create_dir_all(paths::css_dir(&config_dir)).map_err(Error::ConfigGenFailed)?;
    fs::create_dir_all(paths::code_highlight_dir(&config_dir)).map_err(Error::ConfigGenFailed)?;

    config::generate::generate_config_files(&paths::css_dir(&config_dir)).await?;

    Ok(())
}

/// Prompt the user for a yes/no answer.
fn prompt_config_generation(question: &str) -> bool {
    print!("{question} (y/N): ");
    std::io::stdout().flush().ok();

    let mut line = String::new();
    if std::io::stdin().read_line(&mut line).is_err() {
        return false;
    }

    matches!(line.trim().to_ascii_lowercase().as_str(), "y" | "yes")
}
