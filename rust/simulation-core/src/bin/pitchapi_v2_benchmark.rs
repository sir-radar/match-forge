use simulation_core::benchmark_synthetic_targets;
use std::env;
use std::process::ExitCode;
use std::time::Instant;

const USAGE: &str = "usage: pitchapi_v2_benchmark [TARGETS [WORKERS]]";

fn main() -> ExitCode {
    match execute() {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}

fn execute() -> Result<(), String> {
    let (targets, workers) = parse_args(env::args().skip(1))?;
    let started = Instant::now();
    let (draws, checksum) =
        benchmark_synthetic_targets(targets, workers).map_err(|error| error.to_string())?;
    let seconds = started.elapsed().as_secs_f64();
    let simulations_per_second = (seconds > 0.0)
        .then(|| draws as f64 / seconds)
        .filter(|rate| rate.is_finite());
    let payload = serde_json::json!({
        "checksum": checksum,
        "draws": draws,
        "seconds": seconds,
        "simulations_per_second": simulations_per_second,
        "synthetic_targets": targets,
        "workers": workers,
    });
    let line = serde_json::to_string(&payload)
        .map_err(|error| format!("cannot serialize benchmark output: {error}"))?;
    println!("{line}");
    Ok(())
}

fn parse_args(args: impl IntoIterator<Item = String>) -> Result<(usize, usize), String> {
    let mut arguments = args.into_iter();
    let targets = match arguments.next() {
        Some(value) => value
            .parse::<usize>()
            .map_err(|_| format!("invalid targets '{value}'; {USAGE}"))?,
        None => 32,
    };
    let workers = match arguments.next() {
        Some(value) => value
            .parse::<usize>()
            .map_err(|_| format!("invalid workers '{value}'; {USAGE}"))?,
        None => 4,
    };
    if let Some(extra) = arguments.next() {
        return Err(format!("unexpected argument '{extra}'; {USAGE}"));
    }
    Ok((targets, workers))
}
