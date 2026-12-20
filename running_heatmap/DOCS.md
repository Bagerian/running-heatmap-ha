# Running Heatmap

## Using intervals.icu

1. Sign in to [intervals.icu](https://intervals.icu/settings) and open **Settings**.
2. Scroll to **Developer Settings**. Copy the **API key** and the **Athlete ID**.
3. In Home Assistant, open this app's **Configuration** tab, paste both, and select **Save**.
4. Start (or restart) the app, then select **Open web UI**.

The first map can take from a few minutes to over an hour. Later updates only download what is new.

**Activities that reached intervals.icu through Strava can't be downloaded**, because Strava doesn't allow it. Connect your watch (Garmin, Coros, Polar, Suunto and so on) directly to intervals.icu, or add a Strava export.

## Using a Strava export

1. On the Strava website, open **Settings > My Account > Download or Delete Your Account** and choose **Download Request**. This does not delete anything.
2. Strava emails you a link to a ZIP file. Download it and don't unpack it.
3. Copy the ZIP into the `running-heatmap` folder inside Home Assistant's `share` folder, for example with the **Samba share** app.
4. Open the heatmap and press **Update now**.

The top of the **Activities** page says how many activities were found in the export. To refresh it later, copy a newer ZIP to the same folder. Activities found in both sources are shown once.

## Settings

| Setting | What it does |
|---|---|
| Past months to import | The only past months the app asks for, such as `2016-07..2016-12, 2018-04`. |
| Import everything from | All activities from this month on are imported. Leave both settings empty to import your whole history. |
| Update every (hours) | How often to check for new activities. `0` turns the schedule off. |
| Map detail | 12 to 17. Higher is sharper when zoomed in, but needs several times more time, memory and disk space per step. The app lowers it by itself when memory is short. |
| Include walks / rides | Adds those activity types. |
| Stadia Maps API key | Adds two extra background maps. |

Restart the app after changing a setting.

## Hiding an activity

Open the heatmap, select **Activities**, press **exclude** on a row, then **Update now**.

## If something goes wrong

- **"intervals.icu refused the login"**: copy the API key and athlete ID again, without spaces.
- **"The device ran out of memory"**: lower **Map detail** by one and restart the app.
- **"intervals.icu asked the app to slow down"**: nothing to do. The app carries on by itself in an hour.
- **An activity is missing**: open **Activities** and choose **Not on the map**. The **On map?** column gives the reason. If the activity isn't listed at all, check that its month is in the settings.
- **No activities found**: indoor activities have no GPS and are left out. Walks and rides are off until you turn them on.
- Anything else: the **Log** tab shows what the app was doing.

## Privacy

Your activities and keys stay on your Home Assistant device. Your browser loads background maps and the map library from public servers, so those servers can see which area you are looking at.

## License

Based on [akanz1/running-heatmap](https://github.com/akanz1/running-heatmap) by Andreas Kanz, under PolyForm Noncommercial 1.0.0: free for personal use, not for commercial use.
