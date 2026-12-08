use super::*;

/// Vectors shared with `python/football/tests/test_pitchapi_simulation_reference.py`.
const GOLDEN: &str = include_str!("../../../tests/fixtures/pitchapi-simulation-golden-v1.json");

fn golden() -> Value {
    serde_json::from_str(GOLDEN).unwrap()
}

fn golden_run(key: &str) -> (Vec<u8>, String, Value) {
    let run = golden()["runs"][key].clone();
    (
        run["input"].as_str().unwrap().as_bytes().to_vec(),
        run["input_sha256"].as_str().unwrap().to_owned(),
        run,
    )
}

fn batch_counts<'a>(events: impl Iterator<Item = &'a Vec<u64>>) -> Value {
    serde_json::to_value(events.collect::<Vec<_>>()).unwrap()
}

fn atoms() -> Vec<ScoreAtomV1> {
    vec![
        ScoreAtomV1 {
            away_goals: Some(0),
            home_goals: Some(0),
            kind: AtomKindV1::ExactScore,
            probability: 0.5,
        },
        ScoreAtomV1 {
            away_goals: Some(0),
            home_goals: Some(1),
            kind: AtomKindV1::ExactScore,
            probability: 0.5,
        },
        ScoreAtomV1 {
            away_goals: None,
            home_goals: None,
            kind: AtomKindV1::UnresolvedTail,
            probability: 0.0,
        },
    ]
}

fn input() -> SimulationInputV1 {
    let atoms = atoms();
    SimulationInputV1 {
        algorithm_version: ALGORITHM_VERSION.into(),
        analytic_probabilities: analytic_probabilities(&atoms),
        forecast_probability_sha256: sha256(&canonical_bytes(&atoms).unwrap()),
        atoms,
        canonical_match_id: "synthetic-match-1".into(),
        forecast_artifact_sha256: "a".repeat(64),
        forecast_id: "synthetic-forecast-1".into(),
        model_artifact_sha256: "b".repeat(64),
        policy_sha256: POLICY_SHA256.into(),
        protocol_id: PROTOCOL_ID.into(),
        schema_version: "PitchApiSimulationInputV1".into(),
        seed_schedule_id: SEED_SCHEDULE_ID.into(),
        simulation_count: SIMULATION_COUNT,
    }
}

fn v3_input() -> SimulationInputV1 {
    SimulationInputV1 {
        policy_sha256: V3_POLICY_SHA256.into(),
        protocol_id: V3_PROTOCOL_ID.into(),
        seed_schedule_id: V3_SEED_SCHEDULE_ID.into(),
        ..input()
    }
}

fn v4_input() -> SimulationInputV1 {
    SimulationInputV1 {
        algorithm_version: V4_ALGORITHM_VERSION.into(),
        policy_sha256: V4_POLICY_SHA256.into(),
        protocol_id: V4_PROTOCOL_ID.into(),
        seed_schedule_id: V4_SEED_SCHEDULE_ID.into(),
        ..input()
    }
}

#[test]
fn splitmix64_matches_published_vector() {
    let mut rng = SplitMix64::new(0);
    assert_eq!(rng.next_u64(), 0xe220_a839_7b1d_cdaf);
    assert_eq!(rng.next_u64(), 0x6e78_9e6a_a1b9_65f4);
    assert_eq!(rng.next_u64(), 0x06c4_5d18_8009_454f);
}

#[test]
fn seeds_repeat_and_isolate_targets() {
    let base = base_seed_commitment(&"c".repeat(64));
    assert_eq!(
        hex_bytes(&base),
        "c4f0050e1627a07a4e2030beb1b20df55d62549ce4a35e7e2b1ff2d77487560e"
    );
    assert_eq!(
        hex_bytes(&batch_seed(&base, "synthetic-match-1", 0)),
        "a185788a8fcce44299ba16d6e236609aebd759b1cdce490f9ead24fe2fd2fe51"
    );
    assert_eq!(batch_seed(&base, "a", 0), batch_seed(&base, "a", 0));
    assert_ne!(batch_seed(&base, "a", 0), batch_seed(&base, "b", 0));
    assert_ne!(batch_seed(&base, "a", 0), batch_seed(&base, "a", 1));
}

#[test]
fn replay_is_stable_across_worker_counts_and_hashes() {
    let one = run(&input(), &"d".repeat(64), 1).unwrap();
    let four = run(&input(), &"d".repeat(64), 4).unwrap();
    assert_eq!(one, four);
    assert_eq!(
        one.canonical_bytes().unwrap(),
        four.canonical_bytes().unwrap()
    );
    assert_eq!(one.sha256().unwrap(), four.sha256().unwrap());
}

#[test]
fn v3_replay_is_stable_and_rejects_v2_identity() {
    let value = v3_input();
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    assert_eq!(parse_canonical_input_v3(&bytes, &hash).unwrap(), value);
    assert_eq!(
        run_v3(&value, &hash, 1).unwrap(),
        run_v3(&value, &hash, 4).unwrap()
    );
    assert_eq!(
        parse_canonical_input(&bytes, &hash).unwrap_err().code,
        "UNSUPPORTED_IDENTITY"
    );
}

#[test]
fn v4_distribution_gate_replays_across_worker_counts() {
    let value = v4_input();
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    let one = run_v4(&value, &hash, 1).unwrap();
    let four = run_v4(&value, &hash, 4).unwrap();
    assert_eq!(one, four);
    assert_eq!(one.status, "PASS");
    assert!(one.total_variation <= one.total_variation_limit);
    assert_eq!(parse_canonical_input_v4(&bytes, &hash).unwrap(), value);
}

#[test]
fn v4_recomputes_analytic_indicators_from_atoms() {
    let mut value = v4_input();
    value.analytic_probabilities[0].probability = 0.4;
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    assert_eq!(
        parse_canonical_input_v4(&bytes, &hash).unwrap_err().code,
        "ANALYTIC_REDUCTION_MISMATCH"
    );
    assert_eq!(
        run_v4(&value, &hash, 1).unwrap_err().code,
        "ANALYTIC_REDUCTION_MISMATCH"
    );
}

#[test]
fn v4_distribution_gate_has_pass_warning_and_fail_paths() {
    let event = |index: usize, error: f64| V4EventValidationV1 {
        absolute_error: error,
        analytic_probability: 0.0,
        batch_counts: vec![0; 4],
        count: 0,
        event_id: format!("event-{index}"),
        simulated_probability: 0.0,
    };
    let pass: Vec<_> = (0..62).map(|index| event(index, 0.0)).collect();
    assert_eq!(validate_v4_distribution(&pass).unwrap(), (0.0, vec![]));

    let warning: Vec<_> = (0..62)
        .map(|index| event(index, if index == 61 { 0.009 } else { 0.0 }))
        .collect();
    let (_, warnings) = validate_v4_distribution(&warning).unwrap();
    assert_eq!(warnings, vec!["event-61 exceeds event warning limit"]);

    let fail: Vec<_> = (0..62)
        .map(|index| event(index, if index < 36 { 0.001 } else { 0.0 }))
        .collect();
    assert_eq!(
        validate_v4_distribution(&fail).unwrap_err().code,
        "DISTRIBUTION_PARITY_FAILURE"
    );
}

#[test]
fn diagnostic_replay_is_stable_across_worker_counts() {
    let value = v3_input();
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    let one = diagnose_v3(&value, &hash, 1, 6_250).unwrap();
    let four = diagnose_v3(&value, &hash, 4, 6_250).unwrap();
    assert_eq!(one.events, four.events);
    assert_eq!(one.batch_seed_ids, four.batch_seed_ids);
    assert_eq!(one.simulation_count, 25_000);
    assert_eq!(four.simulation_count, 25_000);
}

#[test]
fn asymmetric_score_cells_are_not_reversed() {
    for (home, away) in [(1, 4), (4, 1), (0, 5), (5, 0), (2, 3), (3, 2)] {
        let atoms = vec![
            ScoreAtomV1 {
                away_goals: Some(away),
                home_goals: Some(home),
                kind: AtomKindV1::ExactScore,
                probability: 1.0,
            },
            ScoreAtomV1 {
                away_goals: None,
                home_goals: None,
                kind: AtomKindV1::UnresolvedTail,
                probability: 0.0,
            },
        ];
        let mut value = v3_input();
        value.atoms = atoms;
        value.forecast_probability_sha256 = sha256(&canonical_bytes(&value.atoms).unwrap());
        value.analytic_probabilities = analytic_probabilities(&value.atoms);
        let bytes = canonical_bytes(&value).unwrap();
        let output = diagnose_v3(&value, &sha256(&bytes), 4, 10).unwrap();
        let label = |goals: u16| {
            if goals < 5 {
                goals.to_string()
            } else {
                "5+".into()
            }
        };
        let expected = format!("score:{}-{}", label(home), label(away));
        let reversed = format!("score:{}-{}", label(away), label(home));
        let counts: BTreeMap<_, _> = output
            .events
            .iter()
            .map(|event| (event.event_id.as_str(), event.count))
            .collect();
        assert_eq!(counts[expected.as_str()], 40);
        if expected != reversed {
            assert_eq!(counts[reversed.as_str()], 0);
        }
    }
}

#[test]
fn unresolved_tail_never_becomes_exact_score_events() {
    let atoms = vec![
        ScoreAtomV1 {
            away_goals: Some(5),
            home_goals: Some(5),
            kind: AtomKindV1::ExactScore,
            probability: 0.0,
        },
        ScoreAtomV1 {
            away_goals: None,
            home_goals: None,
            kind: AtomKindV1::UnresolvedTail,
            probability: 1.0,
        },
    ];
    let (counts, tails) = Sampler::new(&atoms)
        .unwrap()
        .run_batch([0; 32], 16)
        .unwrap();
    assert_eq!(tails, 16);
    assert!(counts.iter().all(|count| *count == 0));
}

#[test]
fn canonical_round_trip_rejects_hash_and_format_changes() {
    let value = input();
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    assert_eq!(parse_canonical_input(&bytes, &hash).unwrap(), value);
    assert_eq!(
        parse_canonical_input(&bytes, &"0".repeat(64))
            .unwrap_err()
            .code,
        "INPUT_HASH_MISMATCH"
    );
    let pretty = serde_json::to_vec_pretty(&value).unwrap();
    assert_eq!(
        parse_canonical_input(&pretty, &sha256(&pretty))
            .unwrap_err()
            .code,
        "NON_CANONICAL_INPUT"
    );
    assert_eq!(
        parse_canonical_input(b"{", &sha256(b"{")).unwrap_err().code,
        "MALFORMED_INPUT"
    );
}

#[test]
fn canonicalization_is_idempotent_for_small_probabilities() {
    let payload = br#"[{"away_goals":14,"home_goals":1,"kind":"EXACT_SCORE","probability":1.4033441127662814e-13}]"#;
    let once = canonicalize_json(payload).unwrap();
    assert_eq!(canonicalize_json(&once).unwrap(), once);
    let typed = canonicalize_atoms_json(payload).unwrap();
    assert_eq!(canonicalize_atoms_json(&typed).unwrap(), typed);

    let mut value = v3_input();
    value.atoms[0].probability = 1.403_344_112_766_281_4e-13;
    value.atoms[1].probability = 1.0 - value.atoms[0].probability;
    value.forecast_probability_sha256 = sha256(&canonical_bytes(&value.atoms).unwrap());
    value.analytic_probabilities = analytic_probabilities(&value.atoms);
    let bytes = canonical_bytes(&value).unwrap();
    assert_eq!(
        parse_canonical_input_v3(&bytes, &sha256(&bytes)).unwrap(),
        value
    );
}

#[test]
fn invalid_probabilities_counts_atoms_and_worker_fail_closed() {
    let mut value = input();
    value.atoms[0].probability = f64::NAN;
    assert_eq!(
        validate_input_for(&value, PROTOCOL_ID, POLICY_SHA256, SEED_SCHEDULE_ID)
            .unwrap_err()
            .code,
        "INVALID_PROBABILITY"
    );
    value = input();
    value.atoms[0].probability = 1.1;
    assert_eq!(
        validate_input_for(&value, PROTOCOL_ID, POLICY_SHA256, SEED_SCHEDULE_ID)
            .unwrap_err()
            .code,
        "INVALID_PROBABILITY"
    );
    value = input();
    value.simulation_count -= 1;
    assert_eq!(
        validate_input_for(&value, PROTOCOL_ID, POLICY_SHA256, SEED_SCHEDULE_ID)
            .unwrap_err()
            .code,
        "INVALID_SIMULATION_COUNT"
    );
    assert_eq!(
        run(&input(), &"d".repeat(64), 0).unwrap_err().code,
        "INVALID_WORKER_COUNT"
    );
}

#[test]
fn precision_boundary_proves_exact_count() {
    let pass = clopper_pearson(56_230, 112_460, 0.05 / 62.0).unwrap();
    let fail = clopper_pearson(56_228, 112_456, 0.05 / 62.0).unwrap();
    assert!((pass.upper - pass.lower) / 2.0 <= 0.005);
    assert!((fail.upper - fail.lower) / 2.0 > 0.005);
}

#[test]
fn analytic_reduction_has_all_62_events_and_normalizes_partitions() {
    let values = analytic_probabilities(&atoms());
    assert_eq!(values.len(), 62);
    let map: BTreeMap<_, _> = values
        .into_iter()
        .map(|v| (v.event_id, v.probability))
        .collect();
    assert_eq!(
        map["outcome:home_win"] + map["outcome:draw"] + map["outcome:away_win"],
        1.0
    );
    assert_eq!(map["btts:yes"] + map["btts:no"], 1.0);
}

#[test]
fn synthetic_benchmark_is_parallel_deterministic() {
    assert_eq!(
        benchmark_synthetic_targets(3, 1).unwrap(),
        benchmark_synthetic_targets(3, 4).unwrap()
    );
}

/// The frozen V2 and V3 builds ran on macOS arm64. Their result carries
/// Clopper-Pearson bounds computed through the platform maths library, so the
/// result hash is only reproducible there. Counts are reproducible everywhere.
const FROZEN_BUILD_PLATFORM: bool = cfg!(all(target_os = "macos", target_arch = "aarch64"));
const INTERVAL_FIELDS: [&str; 3] = [
    "parity_interval_99_familywise",
    "precision_half_width",
    "precision_interval_95_familywise",
];

fn without_interval_bounds(mut output: Value) -> Value {
    for event in output["events"].as_array_mut().unwrap() {
        for field in INTERVAL_FIELDS {
            event.as_object_mut().unwrap().remove(field);
        }
    }
    output
}

fn interval_bounds(output: &Value) -> Vec<f64> {
    let bound = |value: &Value| value.as_f64().unwrap();
    output["events"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|event| {
            [
                bound(&event["parity_interval_99_familywise"]["lower"]),
                bound(&event["parity_interval_99_familywise"]["upper"]),
                bound(&event["precision_half_width"]),
                bound(&event["precision_interval_95_familywise"]["lower"]),
                bound(&event["precision_interval_95_familywise"]["upper"]),
            ]
        })
        .collect()
}

#[test]
fn golden_fixture_outputs_are_reproduced_for_every_worker_count() {
    for workers in 1..=4 {
        let (bytes, hash, run) = golden_run("v2");
        let output = super::run(
            &parse_canonical_input(&bytes, &hash).unwrap(),
            &hash,
            workers,
        );
        let output = output.unwrap();
        assert_eq!(
            batch_counts(output.events.iter().map(|event| &event.batch_counts)),
            run["batch_counts"]
        );
        if FROZEN_BUILD_PLATFORM {
            assert_eq!(output.sha256().unwrap(), run["output_sha256"]);
        }

        let (bytes, hash, run) = golden_run("v3");
        let output = run_v3(
            &parse_canonical_input_v3(&bytes, &hash).unwrap(),
            &hash,
            workers,
        );
        let output = output.unwrap();
        let expected: Value = serde_json::from_str(run["output"].as_str().unwrap()).unwrap();
        let actual = serde_json::to_value(&output).unwrap();
        for (actual, expected) in interval_bounds(&actual)
            .into_iter()
            .zip(interval_bounds(&expected))
        {
            assert!((actual - expected).abs() <= 1e-9);
        }
        assert_eq!(
            without_interval_bounds(actual),
            without_interval_bounds(expected)
        );
        if FROZEN_BUILD_PLATFORM {
            assert_eq!(output.sha256().unwrap(), run["output_sha256"]);
        }

        let (bytes, hash, run) = golden_run("v4");
        let output = run_v4(
            &parse_canonical_input_v4(&bytes, &hash).unwrap(),
            &hash,
            workers,
        );
        let output = output.unwrap();
        assert_eq!(output.sha256().unwrap(), run["output_sha256"]);
        assert_eq!(
            batch_counts(output.events.iter().map(|event| &event.batch_counts)),
            run["batch_counts"]
        );
    }
}

#[test]
fn golden_fixture_pins_atom_canonicalization_and_number_format() {
    let fixture = golden();
    let (bytes, hash, _) = golden_run("v3");
    let input = parse_canonical_input_v3(&bytes, &hash).unwrap();
    let canonical = canonical_bytes(&input.atoms).unwrap();
    assert_eq!(
        String::from_utf8(canonical.clone()).unwrap(),
        fixture["canonical_atoms"].as_str().unwrap()
    );
    assert_eq!(sha256(&canonical), fixture["forecast_probability_sha256"]);
    for vector in fixture["number_format_vectors"].as_array().unwrap() {
        let parsed: f64 = vector["python"].as_str().unwrap().parse().unwrap();
        assert_eq!(
            String::from_utf8(canonical_bytes(&parsed).unwrap()).unwrap(),
            vector["rust"].as_str().unwrap()
        );
    }
}

#[test]
fn diagnostic_counts_match_for_every_worker_count() {
    let (bytes, hash, _) = golden_run("v3");
    let input = parse_canonical_input_v3(&bytes, &hash).unwrap();
    let serial = diagnose_v3(&input, &hash, 1, 1_000).unwrap();
    for workers in 2..=4 {
        let parallel = diagnose_v3(&input, &hash, workers, 1_000).unwrap();
        assert_eq!(parallel.events, serial.events);
        assert_eq!(parallel.worker_count, workers);
    }
    assert_eq!(
        diagnose_v3(&input, &hash, 5, 1_000).unwrap_err().code,
        "INVALID_WORKER_COUNT"
    );
}

#[test]
fn goal_totals_beyond_u16_do_not_overflow() {
    let indexes = event_indexes(u16::MAX, u16::MAX);
    assert_eq!(indexes[0], 35);
    assert_eq!(indexes[1], 37);
    assert_eq!(&indexes[3..8], &[41, 43, 45, 47, 49]);
    assert_eq!(indexes[10], 60);
    assert_eq!(event_indexes(u16::MAX, 1)[10], 60);
    assert_eq!(
        event_indexes(2, 1),
        [13, 36, 39, 41, 43, 45, 48, 50, 52, 54, 58]
    );
}

#[test]
fn identity_errors_name_the_expected_protocol() {
    let error = run_v3(&input(), &"d".repeat(64), 1).unwrap_err();
    assert_eq!(error.code, "UNSUPPORTED_IDENTITY");
    assert!(error.message.ends_with(V3_PROTOCOL_ID));
}

#[test]
fn exact_atom_without_goals_is_rejected_before_sampling() {
    let mut atoms = atoms();
    atoms[0].home_goals = None;
    assert_eq!(Sampler::new(&atoms).err().unwrap().code, "INVALID_ATOMS");
}

#[test]
fn diagnose_v3_populates_unresolved_tail_and_fails_fast_on_overflow() {
    let value = v3_input();
    let bytes = canonical_bytes(&value).unwrap();
    let hash = sha256(&bytes);
    assert_eq!(
        diagnose_v3(&value, &hash, 1, u64::MAX).unwrap_err().code,
        "ARITHMETIC_OVERFLOW"
    );
    assert_eq!(
        diagnose_v3(&value, &hash, 1, u64::MAX / u64::from(BATCH_COUNT) + 1)
            .unwrap_err()
            .code,
        "ARITHMETIC_OVERFLOW"
    );

    let atoms = vec![
        ScoreAtomV1 {
            away_goals: Some(0),
            home_goals: Some(0),
            kind: AtomKindV1::ExactScore,
            probability: 0.25,
        },
        ScoreAtomV1 {
            away_goals: None,
            home_goals: None,
            kind: AtomKindV1::UnresolvedTail,
            probability: 0.75,
        },
    ];
    let seeds = [[1; 32], [2; 32], [3; 32], [4; 32]];
    let (batches, tails) = sample_batches(&atoms, &seeds, 4, 25).unwrap();
    let events = diagnostic_events(&batches, &tails, 100);
    let tail_event = &events[UNRESOLVED_TAIL_EVENT_INDEX];
    let total_tails: u64 = tails.iter().sum();
    assert!(total_tails > 0);
    assert_eq!(tail_event.event_id, "unresolved_tail");
    assert_eq!(tail_event.batch_counts, tails);
    assert_eq!(tail_event.count, total_tails);
    assert_eq!(tail_event.simulated_probability, total_tails as f64 / 100.0);
    assert_eq!(events[0].count + tail_event.count, 100);
}

#[test]
fn public_entrypoints_reject_invalid_input_sha256() {
    let upper = "A".repeat(64);
    let short = "a".repeat(63);
    let v2 = input();
    let v3 = v3_input();
    let v4 = v4_input();
    for bad_hash in ["not-a-hash", upper.as_str(), short.as_str()] {
        assert_eq!(run(&v2, bad_hash, 1).unwrap_err().code, "MALFORMED_INPUT");
        assert_eq!(
            run_v3(&v3, bad_hash, 1).unwrap_err().code,
            "MALFORMED_INPUT"
        );
        assert_eq!(
            run_v4(&v4, bad_hash, 1).unwrap_err().code,
            "MALFORMED_INPUT"
        );
        assert_eq!(
            diagnose_v3(&v3, bad_hash, 1, 10).unwrap_err().code,
            "MALFORMED_INPUT"
        );
    }
}

#[test]
fn clopper_pearson_rejects_invalid_domain() {
    assert_eq!(
        clopper_pearson(0, 0, 0.05).unwrap_err().code,
        "INTERVAL_FAILURE"
    );
    assert_eq!(
        clopper_pearson(5, 4, 0.05).unwrap_err().code,
        "INTERVAL_FAILURE"
    );
    assert_eq!(
        clopper_pearson(1, 10, 0.0).unwrap_err().code,
        "INTERVAL_FAILURE"
    );
    assert_eq!(
        clopper_pearson(1, 10, 1.0).unwrap_err().code,
        "INTERVAL_FAILURE"
    );
    assert_eq!(
        clopper_pearson(1, 10, f64::NAN).unwrap_err().code,
        "INTERVAL_FAILURE"
    );
}
