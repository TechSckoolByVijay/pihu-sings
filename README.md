# Pihu Sings 🎤

A karaoke studio that runs on this laptop. Add a song (link or file). The app separates the singer
from the music and writes out word-timed lyrics (Hindi + Hinglish). Then she sings along
with the music while the Blue Yeti records her, and you export MP4/MP3/WAV files ready for YouTube.
Everything runs offline.

## Start
Double-click **`Start Pihu Sings.bat`**. The browser opens at http://127.0.0.1:8765.
Keep the black window open while using the app.

## Setup (once)
1. Plug in the Yeti. Plug **wired headphones into the Yeti's headphone jack**.
2. In the app, open **Audio settings**. Choose the Yeti for both Microphone and Headphones (the app also picks it automatically).
3. Click **Test mic** and sing loudly. Set the Yeti's gain knob so the bar stays green and only touches yellow.
4. Click **Calibrate** while holding one ear-cup against the front of the mic. This measures the exact delay so her
   voice lands on the beat. Run it again if you change the mic or headphones.

## Using it
| Step | Where |
|---|---|
| Add a song | Home: paste a link, or drag in a file |
| Wait for processing | ~15 min separation + ~10 min lyrics for a 5-min song (one time per song) |
| Fix lyrics | **Lyrics** tab: paste the correct lyrics and click *Match*, or fix single lines (⏱ now, −/+) |
| Sing | **Sing** tab: Space = start / stop & save, F = full screen |
| Export | **Recordings & export**: voice effect, volumes, fine sync, then Export |

Export formats: MP4 (1080p, H.264, AAC 320k, loudness −14 LUFS, as YouTube recommends) with a lyrics background
or the original video; or MP3 or WAV of the mix, voice only, or music only.

## Files
Each song has its own folder in `library/`: `stems/` (separated music and vocals), `takes/` (raw recordings, never altered),
`exports/` (finished files). The **Open folder** button takes you there.

## Optional: Azure OpenAI for lyrics
Copy `.env.example` to `.env` and fill it in. "Azure OpenAI" then appears as a second engine under Lyrics → Listen again.
