# Refrigerator compressor validation

In a two-cycle field test, `hass-nilm` v0.3.0 detected both compressor cycles from a shared circuit. Its reported energy was 0.4 Wh and 1.0 Wh above the dedicated meter readings. The recorded cycle starts were within about three seconds of the reference. The live `running` sensor took about a minute to turn on because the detector waits for the step to persist.

## Setup

- The integration took its input from the power meter for a shared kitchen circuit. A separate clamp measured the refrigerator as a reference.
- The compressor used a `step` profile with a 50–130 W power band and a 60-second `min_on_s`. The clamp was independent of the detector input.
- Home Assistant Recorder supplied the power samples and state transitions. The completed-cycle sensor supplied `start_time`, `end_time` and `energy_kwh`. All timings below are relative to the reference start or stop of each cycle.

## Results

| Metric | Cycle 1 | Cycle 2 |
| --- | ---: | ---: |
| Duration from clamp power transitions | 43 min 10 s | 32 min 37 s |
| Recorded start after clamp start | ≈3 s | ≈2 s |
| `running` turned on after clamp start | ≈72 s | ≈62 s |
| Recorded end after clamp stop | ≈16 s | ≈16 s |
| Reference energy from the clamp counter | ≈47.4 Wh | ≈35.5 Wh |
| Energy reported by `hass-nilm` | 47.8 Wh | 36.5 Wh |
| Difference relative to the clamp | +0.4 Wh (≈0.8%) | +1.0 Wh (≈2.8%) |

The reference showed startup peaks of about 1.32 and 1.25 kW. The shared meter reported peaks of about 0.62 and 1.02 kW at the same starts. Once settled, compressor power fell toward 62 W by the end of both cycles. The reference settled near 4 W in standby. These peak readings depend on sample timing. The energy comparison uses the change in the clamp's cumulative counter between readings near each cycle boundary, without a separate standby correction. The counter updates less often than power, so the percentage differences are approximate.

The [step detector](../custom_components/hass_nilm/engine/detectors.py) stores the candidate start and integrates provisional energy while it waits for confirmation. On confirmation, it credits that energy to the cycle and publishes `running`. Use the timestamps in the [completed-cycle sensor](../custom_components/hass_nilm/sensor.py) to assess recorded start and end accuracy. Use the `running` transition to assess live alert latency.

## Reproduce the comparison

1. Use a meter dedicated to the appliance as an independent reference. Export Recorder power for the reference and the shared circuit, the `running` transitions, and the completed-cycle attributes. Keep original sample times and align the series on a common time base.
2. Locate compressor starts and stops from sustained power transitions in the reference. Compare the meter's counter delta over each run with the reported cycle energy. Record the counter update interval and any adjustment for standby consumption.
3. Capture several ordinary cycles, a defrost cycle if the appliance has one, and overlaps with other loads such as a microwave or air fryer. Mark confirmed reference cycles and count missed, false, and split detections as well as errors in timing and energy. The two cycles above validate ordinary compressor operation. Defrost and deliberate load overlaps remain to be tested.
4. Replay the same recorded inputs through the [engine](../custom_components/hass_nilm/engine/engine.py) with the current profile and each candidate configuration. Change one parameter at a time. Compare energy per cycle and over the full capture, start and stop errors, false detections, and live confirmation latency. Check the candidate on additional cycles before applying it to a live setup.

## Tuning priorities

- **Start with overlapping loads.** If the reference shows that a known load is distorting the compressor estimate, subtract a metered child load or use `known_loads_json` for a switched load with predictable power. This reduces the demand left for the detector to attribute. Retest isolated runs after making the change.
- **Tune power bands and edge tolerance from several runs.** Include the first compressor run after defrost before narrowing the band. Brief startup peaks vary substantially across meters, so use the sustained step as the primary signal.
- **Treat `min_on_s` as a confirmation setting.** Shortening it can make `running` available sooner and can admit brief unrelated loads. The engine already credits the energy accumulated while it waits. Compare false detections and latency before changing it.
