mod commands;
mod engine_bridge;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            commands::get_version,
            commands::compile_circuit,
            commands::get_lattice_schedule,
            commands::get_candidates,
            commands::get_noise_topology,
            commands::get_qec_status,
            commands::get_latest_run,
            commands::get_latest_qec_report,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Q-OMNISCOPE Studio");
}
