# Changelog

## 2.20.1

- The options on the Configuration tab in Home Assistant are back in one plain list, without groups. Your saved settings are moved back by themselves.
- **Garmin key valid for** is now a dropdown there, as in Settings. New choices: **Not sure** (counts as 1 year) and **No reminder**.
- **Garmin key created on** is filled in with today's date when you save a new key there and restart the app.
- Settings: an eye inside the field shows and hides an API key.

## 2.20.0

- The options on the Configuration tab in Home Assistant were sorted into groups (undone in 2.20.1).

## 2.19.0

- Map: the options, filter and legend have a new look that matches the Settings tab, with dropdowns instead of long lists.
- Activities: select an activity's name to see its details. The link now says **Open in Garmin** or **Open in Strava**.
- Settings: **Show** lets you view a saved API key.

## 2.18.1

- Settings: **Count runs from** now has a date picker, so you can choose an exact day. It is empty by default, which counts all runs. If your Records page suddenly shows older runs, set your date again under Settings.

## 2.18.0

- New **Settings** tab in the heatmap with all the app's settings. **Save and restart** applies them by itself. Saved API keys are never shown. The Configuration tab in Home Assistant still works and shows the same settings.

## 2.17.0

- Upload your Strava export ZIP straight from the heatmap: **Import test** > **Upload Strava ZIP**. No share folder or Samba needed. It shows the progress, carries on after a short connection loss, and reads the activities as soon as it is in. The share folder still works too.

## 2.16.0

- Reminder before your Garmin API key expires. Enter the day you created the key and how long it is valid on the Configuration tab. The heatmap shows a message three weeks before (one week for a 30-day key), and Import test shows the expiry date.

## 2.15.5

- Year in review: the card's warm background glow was missing on the page (only saved pictures had it). Fixed.
- Year in review: the month names under the calendar now sit where each month starts.
- Time-lapse: two places visited on the same day are both shown. Before, the first one was skipped.
- Time-lapse: dragging the slider while the view was moving to another place could leave the wrong place on screen. Fixed.
- Time-lapse: while a video is recorded, the button now says **Stop and save**, so you can end it early. Pausing no longer leaves the button stuck.
- The dark map can only be picked when a Stadia API key is set, instead of showing an empty map.
- The list of excluded activities is saved more safely, so a power cut can't damage it.
- Removed code the app no longer uses. The map is redrawn once after this update.

## 2.15.4

- Year in review: the topographic map on the card shows its real colours (no grey layer over it).
- Year in review: the map credit is no longer printed on the card. It is shown in small text under the card instead.
- Year in review: removed the note about Save as picture.

## 2.15.3

- Time-lapse: with a map, moving to another place no longer fades to black. The old place dims a little, then fades over into the new one once its map has loaded.
- Time-lapse: with No map, the view glides to the next place again (zooming out on long trips), as there is nothing to wait for.
- Time-lapse: the small map in the corner now shows the map background.

## 2.15.2

- Time-lapse: moving to another place is now a fade instead of a flight. The picture fades to black, waits until the new place's map has loaded (at most 3 seconds) and fades back in. The date and totals stay visible.
- Time-lapse: the year labels under the slider now sit where each year starts, so they match the date on the map now that empty months are skipped.
- Time-lapse: a short visit now always gets its full 2 seconds on screen.

## 2.15.1

- Time-lapse: smoother trips between cities and countries. The next place's map loads ahead of time, the playback waits after a flight until the map is in (at most 3 seconds), every place stays on screen for at least 2 seconds, and flights to faraway places take a little longer.

## 2.15.0

- Year in review: move and zoom the map on the card. Drag it, scroll or use the − and + buttons; **Reset** fits all routes again. Each year remembers its view, and Save as picture saves what you see.

## 2.14.1

- Year in review: the card is now the poster design: your routes fill the card, with "MY YEAR OF RUNNING", the year in outline, and your total distance and highlights at the bottom. Saved pictures are 1080 × 1520.
- Year in review: Places is removed, and the app no longer looks up place names online.
- Year in review and Time-lapse: the dark map is now Stadia Alidade Smooth Dark. It uses your Stadia API key from the Configuration tab.
- Time-lapse: the speeds are now 1 month in 2 seconds, 1 month a second and 3 months a second. Months without activities are skipped.

## 2.14.0

- Year in review: the card now says **MY YEAR OF RUNNING**, with the year in large outlined numbers.
- Year in review: new **Every day of the year** calendar, **Time of day** clock and **Places** list. **Month by month** shows last year in grey beside each month.
- Year in review and Time-lapse: choose **No map**, **Dark map** or **Topo map** as the background behind your routes. Saved pictures and videos include the map. Your choice is remembered in the browser.

## 2.13.1

- Time-lapse follows your activities: the view flies to wherever your newest activity is, so trips to other cities and countries are shown too. A small map in the corner shows all your places, with the current one in gold. **Follow** turns this on and off, and dragging or zooming turns it off. **Show all** fits every place in one view.
- Year in review: the "RUNNING HEATMAP" text is gone from the card.

## 2.13.0

- **Year in review**: a new Year tab sums up any year on a card with a small map of your routes, best 5 km against the year before, biggest month, longest run, streak and new personal bests. **Save as picture** saves it as a PNG.
- **Goals**: set a running goal for the year, month or week, or runs per week, on the Configuration tab. The Records page shows your progress, whether you are ahead or behind, and how much a day it takes to make it.
- **Activity details**: press Details in a route's popup on the map, or click a date on the Records page, to see the route, its numbers, the time of every kilometre, elevation and heart-rate charts, and the records it holds.
- **Time-lapse**: a new tab replays your routes in the order you did them, with play, a date slider, speed and **Save video**.
- Per-kilometre times and the charts are filled in for older activities by the next update: Strava ones from the export ZIP if it is in the share folder, Garmin ones by downloading them again.

## 2.12.1

- Too short is now judged by length too: a route is only left out when it stays within 200 m and is under 400 m long, or stays within 100 m. Walks that go up the road and back are no longer left out. Routes already left out as too short are checked again at the next update.

## 2.12.0

- Import test: new look. Three cards at the top: On the map (a total and a bar per year), Strava export and Garmin, each with its numbers and its button. The Garmin test result opens below them.
- Left out: coloured chips filter the list by reason (Too short, No GPS, Excluded, Deleted). Excluded activities get an **Include** button, deleted ones **Restore**, and too-short ones a tick box for **Include selected**.

## 2.11.1

- Fix: short routes you included now really show on the map. An older 200 m filter, inherited from the original project, was still dropping them when the map was drawn.

## 2.11.0

- Routes that cover less than 200 m are now labelled "Too short (under 200 m)" instead of "No GPS". They are still left off the map, but you can tick them under Import test → Left out and press **Include selected**.
- After this update, activities earlier marked "No GPS" are checked once more, so the short ones can be told apart. Garmin activities are downloaded again; Strava ones are read again from the ZIP if it is in the share folder.

## 2.10.0

- New option **New record for (days)** on the Configuration tab: how long a record is marked as new on the Records page. 0 turns the marking off. Default 14.

## 2.9.2

- Records: a new best is now marked by a green trophy with "NEW" and a green "3 days ago" next to its date, instead of the ribbon.

## 2.9.1

- Climbing: a red volcano for each time you've climbed the height of Olympus Mons, with a dim one for the part-way climb. The Olympus Mons line turns red once you've passed it.

## 2.9.0

- Records: records set in the last 14 days are marked. Their card glows green, a new best gets a "NEW" ribbon, and a new 2nd to 5th place gets a green row with a sparkle.

## 2.8.1

- Records: Longest run, Longest time on feet and Most climbing have their own section, Biggest runs.
- Records: the "(runs since …)" note is gone from the Personal records and Speed titles.
- Total distance: progress bars are drawn to scale, so 2% and 0.3% no longer look alike.
- Climbing: shorter Olympus Mons line.

## 2.8.0

- Activities: new **delete** button. A deleted activity is removed for good and not imported again. It can be brought back with **Restore** under Import test → Left out.
- Activities: the number columns, On map? and Actions are centred.
- Records: Usual pace by run length now compares each length with your average pace, and the bars show how many runs there are.
- Fun stats: Total distance also shows the way to the Moon. Climbing also compares with Olympus Mons. Biggest month shows the month next to the distance.

## 2.7.0

- Records: new look for Usual pace by run length and Speed per activity type, with a bar per row.
- Charts: always two per row, so Record progression sits next to Run lengths.
- Fun stats: Biggest month is now a big card with the 2nd and 3rd biggest months under it; Time on your feet moved to the tiles.
- Total distance: distances already covered are shown as ticks, and only the next one gets a progress bar.
- Biggest week shows its dates, e.g. "24 – 30 Aug 2026".

## 2.6.0

- Fun stats: new look. Total distance, climbing and time on your feet are shown big at the top, with bars for how far your distance would take you and a mountain for each Everest climbed. The other stats are compact tiles with icons.
- Coldest and Hottest now also use the temperatures in the Strava export: the weather Strava looked up for the activity, or what the watch measured. The tile says which one it is.
- Longest run, Longest time on feet and Most climbing have a new look and also show the other figures of that run.
- Negative splits removed.

## 2.5.0

- Records page: new look for the ranked cards. Your best time is shown big and gold with a trophy, and places 2–5 are listed below with silver and bronze dots and how far behind the best they are.
- Top speed and Fastest whole run use the same look.
- Dates are smaller and grey.

## 2.4.0

- New setting, Records from: personal records, speed stats and record progression only use runs from this month on. Set to 2026-05.
- Records page: dates link to the activity on Strava or Garmin. Pace and activity name columns removed. Cards without data are hidden.
- Records page: removed average pace per month, longest break, early bird / night owl, favourite time of day and double days. The last 12 months calendar is full width.

## 2.3.0

- New Records page: your 5 best efforts from 400 m to the marathon, longest run, top speeds, pace by run length, negative splits, speed per activity type, six charts and fun stats.
- Each activity's best efforts are worked out once, when it is read, and kept as a few numbers. The Strava export ZIP and Garmin files are read once more for this.
- Strava times on the Activities page are shown in local time instead of UTC.

## 2.2.2

- Colours: walks are violet, mountain bike blue, rides red and gravel rides yellow.
- Map images of activity types you no longer have are deleted, which frees disk space.
- Removed code left over from the original project's command-line tools and from earlier versions of this app.

## 2.2.1

- Runs are pink and walks are blue.
- Import test: removed the title, the description and Copy result.
- Import test: a Garmin test result is no longer shown again after the page is reloaded, and activities that are left out appear only in the Left out table.

## 2.2.0

- Garmin test is now Import test. It checks the Strava export as well, shows how many activities per year are on the map, and lists the ones left out.
- Esri World Topo is always the default background map.
- Only activity types you have activities of are listed in the routes view.
- Darker and more solid route lines, easier to see on light maps.
- Strength training and other activities without distance are left out without downloading them.

## 2.1.1

- Fixed: Garmin refused every download with "406 Not Acceptable".
- One activity that can't be downloaded no longer stops the others. It is tried again at the next update.

## 2.1.0

- Activities without GPS are left out everywhere. Only their number is remembered, so they are never downloaded again.
- Far less storage: only the route line of each activity is kept. The original files are deleted after reading.
- Fixed: Garmin activities could be skipped when Garmin sent them in small portions.
- New, temporary: a Garmin test page that checks the connection and says what happens to each activity of the last year.

## 2.0.0

- New: imports new activities from Garmin Connect, with your own key for Garmin's official Personal API. It continues where your Strava export ends, and activities found in both are shown once.
- Removed: intervals.icu, the past months setting and the start month setting. The whole Strava export is used now.
- Removed from the heatmap view: Metrics (pace, heart rate, steepness, uphill / downhill). Updates are faster and need much less memory.
- Removed from the routes view: segments and the distance numbers on a highlighted route.
- Removed the Dark (DarkMatter) background map.
- The Strava export is also found in `share/running_heatmap` and in a folder inside it.

## 1.3.0

- Strava exports are now read in any account language, including Polish. Real English exports failed too, and work now.
- The Activities page says whether the Strava export was found and how many activities it holds.
- An unpacked export folder works as well as a ZIP.
- A problem with the Strava export no longer stops intervals.icu activities from being drawn.

## 1.2.0

- The Activities page lists everything intervals.icu knows about, says why each missing activity isn't on the map, and sums it up per year.
- Update now checks every chosen period again, not only recent days.
- Activities without a FIT file are fetched as the original GPX or TCX upload.
- FIT files that are damaged part-way are used up to that point.
- Activities are listed month by month, so long lists can't be cut off.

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
