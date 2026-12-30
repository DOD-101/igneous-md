//! Module for the backend server
//!
//! The server accepts new clients and sends communicates with them via message passing.
//!
//! Each client connection is spawned as its own task, sharing a single [Config] between all clients.
//!
//! [`Client`]s are not directly in the server, but rather their [`ClientHandle`] is tracked.
use notify::{INotifyWatcher, Watcher};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};
use tokio::{
    net::{TcpListener, TcpStream},
    spawn,
    sync::RwLock,
    task::{JoinError, JoinHandle, JoinSet},
};

use crate::{
    client::{Client, ClientHandle, ClientInputMsg},
    config::Config,
    errors::Error,
    handshake::{HandshakeError, perform_handshake},
};

/// Server facilitating communication to the clients
#[derive(Debug)]
pub struct Server {
    /// Shared config for the application
    config: Arc<RwLock<Config>>,
    /// ClientHandles and their associated ids
    clients: Arc<RwLock<HashMap<u16, ClientHandle>>>,
    /// JoinSet for tasks for clients
    client_tasks: JoinSet<u16>,
    /// Exit after the last client disconnects
    exit_after_last_client: bool,
}

impl Server {
    /// Creates a new [`Server`].
    pub fn new(config: Config, exit_after_last_client: bool) -> Self {
        Self {
            config: Arc::from(RwLock::from(config)),
            clients: Arc::from(RwLock::from(HashMap::with_capacity(1))),
            client_tasks: JoinSet::default(),
            exit_after_last_client,
        }
    }

    /// Start the server on a new tokio task
    ///
    /// Returns the server task and the bound port. The server exits when its last client
    /// disconnects.
    pub async fn start(mut self, port: u16) -> Result<(JoinHandle<()>, u16), Error> {
        let listener = TcpListener::bind(format!("127.0.0.1:{port}"))
            .await
            .map_err(Error::ServerBindFailed)?;

        let bound_port = listener
            .local_addr()
            .map_err(Error::ServerBindFailed)?
            .port();

        log::info!("Started igneous-md server on port {bound_port}");

        let watcher = self
            .watch_config(&self.config.read().await.config_dir)
            .map_err(Error::ConfigWatchFailed)?;

        let mut client_id = 0;
        let handle = spawn(async move {
            // Keep the watcher alive for as long as the server loop runs.
            let _watcher = watcher;

            loop {
                tokio::select! {
                    Ok(accept_result) = listener.accept() => self.handle_accept(&mut client_id, accept_result.0).await,
                    Some(exited_res) = self.client_tasks.join_next(), if !self.client_tasks.is_empty()
                                        => {
                        self.handle_client_exit(exited_res).await;

                        if self.clients.read().await.is_empty() && self.exit_after_last_client {
                            log::info!("No more clients connected. Shutting down.");
                            break;
                        }
                    },
                }
            }
        });

        Ok((handle, bound_port))
    }

    /// Helper method for accepting new clients
    async fn handle_accept(&mut self, client_id: &mut u16, stream: TcpStream) {
        // we could make this truly async if the need arises
        match tokio::time::timeout(
            Duration::from_secs(1),
            self.spawn_client(stream, *client_id),
        )
        .await
        {
            Ok(Ok(_)) => (),
            Err(e) => {
                log::error!("Upgrading to ws connection timed out: {e}");
                return;
            }
            Ok(Err(e)) => {
                if !e.no_upgrade() {
                    log::error!("Failed to upgrade connection to ws: {e}");
                } else {
                    log::debug!("Connection ended before the ws upgrade completed.")
                }
                return;
            }
        };

        // only increment the client id if we actually spawned a client
        *client_id += 1;
    }

    /// Spawns a new client on a new Websocket connection
    async fn spawn_client(&mut self, tcp: TcpStream, id: u16) -> Result<(), HandshakeError> {
        let (ws_stream, params) = perform_handshake(tcp).await?;

        // hold the lock across the insert to prevent data-races with config updates
        let mut clients = self.clients.write().await;
        let config = self.config.read().await.clone().into();
        let (client, client_handle) = Client::new(id, PathBuf::from(&params.md_path), config);

        self.client_tasks.spawn(client.start(ws_stream, params));
        clients.insert(id, client_handle);

        Ok(())
    }

    /// Helper method for dealing with clients exiting / disconnecting
    async fn handle_client_exit(&mut self, exited_res: Result<u16, JoinError>) {
        let id = match exited_res {
            Ok(id) => id,
            Err(e) => {
                log::error!("A connected client panicked: {e}");
                log::error!(
                    "This is a bug please report it at: https://github.com/DOD-101/igneous-md/tree/master"
                );
                log::error!("The server will continue running, but won't shut down on it's own.");
                return;
            }
        };

        self.clients.write().await.remove(&id);
    }

    /// Start watching the `config_dir`
    ///
    /// On detecting a config update it will update the servers config and broadcast the update to
    /// clients.
    pub fn watch_config(&self, config_dir: &Path) -> notify::Result<INotifyWatcher> {
        let server_config = self.config.clone();
        let clients = self.clients.clone();
        let mut watcher = notify::recommended_watcher({
            let config_dir = config_dir.to_path_buf();

            move |event: notify::Result<notify::Event>| {
                if let Ok(event) = event
                    && !event.kind.is_access()
                {
                    log::info!("Config update");
                    let new_config = match Config::new_from_disk(config_dir.clone()) {
                        Ok(c) => c,
                        Err(e) => {
                            log::error!("Failed to create a new config: {e}");
                            return;
                        }
                    };
                    *server_config.blocking_write() = new_config.clone();

                    let config = Arc::new(new_config);
                    for ch in clients.blocking_read().values() {
                        if let Err(e) = ch
                            .input_tx
                            .try_send(ClientInputMsg::ConfigUpdate(Arc::clone(&config)))
                        {
                            log::warn!("Failed to send updated config to client: {e}")
                        }
                    }
                }
            }
        })?;

        log::info!("Watching config dir: {}", config_dir.to_string_lossy());

        watcher
            .watch(config_dir, notify::RecursiveMode::Recursive)
            .unwrap();

        Ok(watcher)
    }
}
