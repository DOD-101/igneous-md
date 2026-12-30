//! Module containing all CLI related functionality
use clap::{Parser, Subcommand};
use git_version::git_version;
use std::path::PathBuf;

use crate::paths::DEFAULT_CONFIG_DIR;

const VERSION: &str = git_version!(
    args = ["--always", "--dirty=-dirty"],
    prefix = concat!(env!("CARGO_PKG_VERSION"), " ("),
    suffix = ")",
    fallback = concat!(
        env!("CARGO_PKG_VERSION"),
        " (",
        env!("GIT_VERSION_COMMIT"),
        ")"
    )
);

/// Top Level Struct of the CLI
/// For more information see [clap documentation](https://docs.rs/clap/latest/clap/index.html)
#[derive(Parser, Debug)]
#[command(version = VERSION,
    about= "igneous-md | the simple and lightweight markdown viewer",
    long_about = None,
)]
pub struct Cli {
    #[command(subcommand)]
    /// What to do
    pub command: Action,
    /// Log Level, aka. how verbose the application will be.
    #[arg(short, long, default_value = if cfg!(debug_assertions) {"INFO"} else {"WARN"})]
    pub log_level: log::Level,
    /// Change path to the config
    #[arg(long, default_value = DEFAULT_CONFIG_DIR.as_os_str(), value_name = "PATH")]
    pub config: PathBuf,
}

#[derive(Debug, Default, Clone, Copy, strum::Display, strum::EnumIs, clap::ValueEnum)]
#[strum(serialize_all = "lowercase")]
pub enum GenerateConfig {
    /// Prompt the user asking if the config should be generated
    ///
    /// This requires a network connection
    #[default]
    Prompt,
    /// Generate the config without asking
    Auto,
    /// Don't generate the config
    Deny,
}

/// Actions other than launching the server to view markdown
#[derive(Debug, Subcommand)]
pub enum Action {
    /// Launch the background server
    Serve {
        /// Port to run the server on
        #[arg(short, long, default_value = "0", env = "IGNEOUS_PORT")]
        port: u16,
        /// File to write the port the server is running on into
        #[arg(long, default_value = "/tmp/igneous-md", env = "IGNEOUS_PORT_FILE")]
        port_file: PathBuf,
        /// The server will exit after the last client disconnects
        #[arg(short, long)]
        exit_after_last_client: bool,
        /// Config Generation behavior
        #[arg(long, default_value_t, value_enum)]
        generate_config: GenerateConfig,
    },
    /// Generate shell completions
    Completions {
        /// The shell to generate completions for
        shell: clap_complete::Shell,
    },
    /// Generate the default config. Requires an internet connection
    GenerateConfig {
        /// Whether to overwrite the contents of the config dir
        #[arg(short, long)]
        overwrite: bool,
    },
}
