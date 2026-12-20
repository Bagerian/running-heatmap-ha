# Changelog

## 1.1.0

- Imports only chosen months instead of the whole history, which needs far fewer requests.
- Leaves a short pause between requests. If intervals.icu still asks it to slow down, it keeps what it has and continues an hour later.

## 1.0.0

First version, based on [akanz1/running-heatmap](https://github.com/akanz1/running-heatmap) commit `6096595`.

Changes from the original:

- Runs as a Home Assistant app with a sidebar page, settings form and scheduled updates.
- Uses far less memory: GPS points are read one activity at a time, and map detail drops automatically if memory is short.
- The old map stays visible while a new one is built, and survives a failed update.
- intervals.icu sync splits long listings so none are cut off, skips activities with no file, and resumes after an interruption.
- A Strava export can be added as a ZIP file.
- Optional walks and rides.
- The activity list works without a Strava export.
- On phones, an Options button shows and hides the map's panels.
