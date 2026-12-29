//! Experimental data transfer for a second, offline home. Kept out of the
//! two reviewed desktop packages until it has passed the desktop scenarios.

#[cfg(feature = "desktop")]
include!("../transfer/transfer.rs");

#[cfg(not(feature = "desktop"))]
fn main() {
    eprintln!("Для переноса нужен вариант desktop.");
    std::process::exit(2);
}
