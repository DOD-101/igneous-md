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
use std::fs;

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
        } => {
            // TODO: on a fresh install the css dir does not exist, so this fails and the viewer
            // only reports that the server exited. Create the dir or prompt to generate it.
            let config =
                Config::new_from_disk(cli.config.clone()).map_err(Error::ConfigFromDiskFailed)?;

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

            fs::create_dir_all(paths::code_highlight_dir(&cli.config))
                .map_err(Error::ConfigGenFailed)?;

            config::generate::generate_config_files(&paths::css_dir(&cli.config)).await?;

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
