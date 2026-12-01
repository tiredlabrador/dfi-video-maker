# DFI Video Maker: Team Guide

Makes DFI's Instagram videos on your Mac. You don't touch any code.

**Set it up once**: see `INSTALL.md`, or https://tiredlabrador.github.io/dfi-video-maker/

**Open it**: double-click **run** in the `dfi-video-maker` folder. It opens in
your browser and updates itself every time. Leave the Terminal window open while
you work.

## The Dig: track recommendations

A spinning record of the track's cover art, with the title and artist.

1. Drag the audio files onto the page (MP3, FLAC, WAV, AIFF or M4A). One track
   or a whole batch: it's the same list.
2. Check each track's title and artist: click one to change it. Click the
   waveform where the 25-second clip should start, or drag the yellow clip.
3. Press ▶ to hear it. On the right is the video itself, live: what you see and
   hear there is what gets made.
4. Drag the numbers to put tracks in posting order: the files are numbered
   `01`, `02`… to match, even if you move them after rendering.
5. **Render** makes them all, and downloads them as one zip (or saves them into
   the folder you've set with **Save to**). **Even volume** makes every clip as
   loud as the rest: you hear it as you listen. To make just one
   (or make it again after a change), use the **Render** on its row: it keeps
   its number.

**Artwork.** Click a track's record for the choice: the track's own cover, the
DFI artwork, or an image of yours (you can also drop one on the row). "Use the
DFI artwork on every track" is in the same menu. Check the covers before
rendering: bootlegs sometimes have adverts or the wrong album baked in. Beatport's
grey "no artwork" cover is spotted and swapped for the DFI artwork for you.

Your list is remembered, even after a restart. **Clear** starts the next one.

Keys: Space plays and pauses; ↑ ↓ move between tracks; ← → move the clip 1 second
(Shift: 5, Option: a tenth); Delete removes the track. With a number selected,
↑ ↓ move that track up and down the list.

## Video Processor: camera clips, and the Dive In mix series

Start with the **Footage**: click the box to choose a folder of clips, or drop a
folder (or just some clips) anywhere on the page. What happens next depends on
whether you add a mix.

### Clips on their own (no mix)

Each clip is made whole, with its own sound.

1. Your clips appear along the bottom. Click one to show it; drag the bar above
   them to move through it. Space plays it with its sound.
2. Drag the picture to frame it; scroll to zoom. **Whole** shows all of it with
   a blurred copy filling the rest. Clips with black bars start like that, bars
   removed.
3. **Style** on the right: the footage look and the graphics. **Details** only
   appear when the tape or the name is switched on.
4. **Preview clip** renders a few seconds from where you are, with every effect
   (the ghost only shows here and in the export). Then **Export**: untick any
   clips you don't want.

Keys: Space plays and pauses; ← → move 1 second (Shift: 5); [ and ] go to the
previous or next clip.

### Dive In: clips cut from a mix

A video per clip, made from the DJ's photo or the camera footage.

1. **Mix**: drop it anywhere on the page, or paste its SoundCloud link (unlisted
   ones work: on the track, Share, then Copy link). The footage (if chosen) is searched
   for it; the white strip on the timeline shows what was filmed. **Remove**
   under the mix goes back to the clips on their own.
2. **Photo** (optional): for photo clips and the cover. **Details**: the artist's
   name and the episode, e.g. `02.01`.
3. **Clips**: click the timeline to move the playhead (the viewer shows that
   moment), then **+ Clip** (or double-click) to add a clip there. Drag a clip
   to move it. Each clip uses the footage or the photo: switch it above the
   viewer. Drag the picture to frame it; scroll to zoom.
4. **Style** on the right, then **Preview clip** and **Export**, as above.

Keys: Space plays and pauses; ← → nudge the clip (Shift: 5 seconds); A adds a
clip; Delete removes it; [ and ] jump between clips.

Pick the video's shape under the viewer: 4:5 for posts, 9:16 for Reels. The
page remembers where you were, even after a restart. If a name uses a letter
the brand font doesn't have (Ł, Č, Ж and the like), the page warns you: it won't
appear in the video.

### The cover for SoundCloud

Choose a **Photo** (nothing else is needed), fill in the artist and episode,
drag the picture to frame it, then **Export cover (1:1 JPG)** under the photo.
It's separate from the videos, so make it whenever you like.

## Saving

**Save to**, at the top, sends finished files straight into a folder (the week's
folder in Drive, say) instead of Downloads. It asks before replacing anything.

## If something goes wrong

- **The page says ffmpeg or a font is missing**: see `INSTALL.md`.
- **The page says the app has stopped**: its Terminal window was closed.
  Double-click **run** again and the page carries on.
- **Anything else**: copy the message and send it to Dom.

The old Colab notebook still works as a fallback: see `docs/COLAB_GUIDE.md`.
