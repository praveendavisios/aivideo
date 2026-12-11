"""Camera vision for Mab Cat (docs/mabcat/VISION.md).

The teacher never waits for the camera. Everything here is optional: with no camera, a broken camera, or the
vision worker down, teaching goes on exactly as before (answers, taps and voice only).

  quality.py  brightness / sharpness / frozen check of one JPEG (Pillow, runs in the server)
  client.py   the vision worker over HTTP, with a 1 s timeout and a circuit breaker
  health.py   camera faults, fix hints, notifications
  state.py    learning state for a session (engaged, confused, frustrated, distracted, away, writing)
  manager.py  one Camera per robot: frame sources, modes, the lesson loop, reactions

No picture is stored anywhere: a frame lives in memory while it is measured and analysed, then is dropped.
"""
