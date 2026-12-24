# Running Heatmap

## Past activities: your Strava export

1. On the Strava website, open **Settings > My Account > Download or Delete Your Account** and choose **Request Your Archive**. This does not delete anything.
2. Strava emails you a link to a ZIP file. Download it and don't unpack it.
3. Open the heatmap, go to **Import test** and press **Upload Strava ZIP**. The app reads it straight away.

If you prefer, copy the ZIP into the `running-heatmap` folder inside Home Assistant's `share` folder yourself, for example with the **Samba share** app, and press **Update now**.

To add newer activities later, request a new archive and upload that. The newest export replaces the previous one, and activities already read are passed over.

The **Import test** page says how many activities were found in the export. The export can be in any language.

The app keeps only the route of each activity, so you can delete the ZIP once that line appears.

## New activities: Garmin Connect

1. Sign in at [connect.garmin.com](https://connect.garmin.com/app/settings/personalApiToken) and open **Settings > Personal API Key**.
2. Select **Create Key**, accept the terms and choose how long it should last. The longest is one year.
3. Copy the key straight away. Garmin shows it only once.
4. In the heatmap, open **Settings** and paste the key. Under **Key valid for** choose the same length as on the Garmin website. Press **Save and restart**.

The app continues where your Strava export ends, so add the export first. Without an export it starts with the last 30 days. Activities found in both places are shown once.

With the date filled in, the heatmap reminds you three weeks before the key expires (one week for a 30-day key), and **Import test** shows the expiry date. Create a new key and enter it the same way, with its new date. Garmin also sends an email about a week before.

## Settings

| Setting | What it does |
|---|---|
| Garmin API key | Turns on the import of new activities. |
| Garmin key created on | The day you created the key, for example `2026-12-24`. Turns on the reminder before it expires. Filled in with today's date when you add a new key; change it if you made the key earlier. |
| Garmin key valid for | How long the key lasts: 30 days, 90 days, 180 days or 1 year, as chosen on the Garmin website. **Not sure** counts as 1 year, **No reminder** turns the reminder off. |
| Records from / Count runs from | Day from which runs count for personal records and speed stats, for example `2026-05-01`. Empty, the default, uses all runs. |
| New record for (days) | How long a record is marked as new on the Records page, counted from the day of the activity. `0` turns it off. Default 14. |
| Goal for the year / per month / per week (km), Runs per week | Running goals shown at the top of the Records page. `0` means no goal. |
| Update every (hours) | How often to check for new activities. `0` turns the schedule off. |
| Map detail | 12 to 17. Higher is sharper when zoomed in, but needs several times more time, memory and disk space per step. The app lowers it by itself when memory is short. |
| Include walks / rides | Adds those activity types. |
| Stadia Maps API key | Adds two extra background maps, and the dark map on the Year and Time-lapse pages. |

Change them in the heatmap under **Settings**: **Save and restart** applies them by itself. Saved keys are hidden until you press the eye in the field. The same settings are on the app's **Configuration** tab in Home Assistant; restart the app after changing them there.

## Records

The **Records** page shows your best efforts, speed stats, charts and fun stats. Records are for runs only. Personal records and speed stats use runs from the **Count runs from** day on, if you set one, because older recordings can be less accurate. Longest run, longest time on feet, most climbing, the charts and the fun stats use all runs.

Records set in the last 14 days are marked as new: the card glows green, a new best gets a green trophy with "NEW", and a new 2nd to 5th place gets a green row. Change the number of days with **New record for (days)**.

Times come from GPS, so they can differ by a few seconds from Strava or Garmin. Efforts faster than the world record or slower than 15 min/km are treated as GPS errors and left out. After an update from an older version, keep the Strava ZIP in the share folder until the Records page no longer says that runs have no times.

## Goals

Set a running goal under **Settings**: for the year, per month, per week, or a number of runs per week. The Records page then starts with your progress: a ring for the year with how far ahead or behind schedule you are and how much a day it takes to make it, a line of your distance against a steady pace, and bars for the week and month. Goals count runs and trail runs.

## Activity details

Click a route on the map in **Routes** view and press **Details**, or click a date on the Records page. The panel shows the route on a map, its distance, time, pace, climb, heart rate and temperature, the time of every kilometre, elevation and heart-rate charts, and the records it holds. **Open in Garmin** or **Open in Strava** takes you to the original.

The time per kilometre and the charts are worked out from the original file. For activities imported before version 2.13 they are filled in by the next update: Strava activities are read again from the export ZIP if it is still in the share folder, and Garmin activities are downloaded again.

## Year in review

The **Year** tab sums up a year on a poster-style card: your routes fill the card, with your total distance, number of activities, time, climbing, best 5 km against the year before, longest activity, top month and longest streak. Beside the card you'll find every day of the year, your distance month by month (last year in grey next to it), what time of day you usually start, and the year in numbers. Drag the map on the card to move it, and scroll or use **−** and **+** below it to zoom. **Reset** fits all your routes again. Each year remembers its own view in your browser. Pick another year from the list. The background list puts your routes on a dark map (Stadia Alidade Smooth Dark) or a topographic map (Esri) instead of black. **Save as picture** saves the card as a PNG to keep or send. It is made in your browser.

The dark map comes from Stadia Maps and needs your Stadia API key under **Settings** (free at stadiamaps.com).

## Time-lapse

The **Time-lapse** tab replays your routes in the order you did them. New routes glow and older ones fade into the background. Press play, drag the slider to any date and pick a speed. Months without any activities are skipped. With **Follow** on, the view moves to wherever your newest activity is, so trips elsewhere are shown too; the small map in the corner shows all your places. Dragging or scrolling turns Follow off, and **Show all** fits every place in one view. The background list puts the routes on a dark (Stadia) or topographic map. With a map, moving to another place is a soft fade: the old place dims a little, the playback waits until the new map is in (at most 3 seconds), then it fades over into the new place. Without a map the view glides there instead, zooming out on long trips. Every place stays on screen for at least 2 seconds, even a one-day trip. The small map in the corner shows the map background too. **Save video** plays it from the start and saves it as a video file (WebM in most browsers). Press **Stop and save** to end it early. Video recording works in Chrome, Edge and Firefox on a computer.

## Hiding or deleting an activity

Open the heatmap and select **Activities**. Select an activity's name to see its details, or **Open in Garmin** / **Open in Strava** to go to the website.

- **exclude** hides an activity from the map. Press **include** to show it again.
- **delete** removes it for good: from the map, the records and the app's storage. It is not imported again, from Strava or Garmin.

Press **Update now** afterwards to redraw the map.

Routes that stay within 200 m and are under 400 m long are left out as well, and so is anything that stays within 100 m, because these are usually indoor sessions where the GPS wandered. A walk that goes up the road and back is long enough to stay on the map. They are listed under **Import test → Left out** as "Too short (under 200 m)". To show a real one, such as a very short walk, tick it and press **Include selected**, then **Update now**.

Deleted by mistake? Open **Import test**, find it under **Left out** and press **Restore**, then **Update now**. A Strava activity can only come back while your Strava export ZIP is in the share folder; if you deleted it, upload it again.

## If something goes wrong

- **"Garmin refused the API key"**: the key expired, was deleted or wasn't copied completely. Create a new one.
- **"Garmin asked the app to slow down"**: nothing to do. The app carries on by itself in an hour.
- **"The device ran out of memory"**: lower **Map detail** by one and restart the app.
- **A Garmin activity is missing**: open **Import test** and press **Test Garmin**. It lists every activity of the last year with the reason.
- **An activity is missing**: open **Activities** and choose **Not on the map**. The **On map?** column gives the reason. Activities without GPS, such as indoor ones, are not listed. Walks and rides are off until you turn them on.
- Anything else: the **Log** tab shows what the app was doing.

## Privacy

Your activities and keys stay on your Home Assistant device. The Garmin key is sent only to Garmin. Your browser loads background maps and the map library from public servers, so those servers can see which area you are looking at.

## License

Based on [akanz1/running-heatmap](https://github.com/akanz1/running-heatmap) by Andreas Kanz, under PolyForm Noncommercial 1.0.0: free for personal use, not for commercial use.
