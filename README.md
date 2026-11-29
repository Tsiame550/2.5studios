# 2.5 Studios

A marketplace to sell, buy and discover beats, songs, sample packs and music tools.
Flask + SQLite on the backend, plain HTML/CSS/JS on the front.


## Listening release check

Run on iOS Safari and Android Chrome using a test listener and a catalogue with playable previews.

1. In Discover, search for a known track and start its preview.
2. Open its track page while the preview is still playing. Confirm playback and the timer continue.
3. Save the track, then open the Listening hub. Confirm it appears in Saved tracks and Recently played.
4. Search for something with zero matches and use a genre or tempo suggestion to recover.
5. Open **Listening metrics** in the owner console. Confirm the search, start and save counts reflect the test.

Use a staging catalogue so test activity stays out of the live report.
