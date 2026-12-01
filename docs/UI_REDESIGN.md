# UI redesign (Oct 2026)

Why: features were added one at a time, so the pages grew into long forms with a
lot of explanatory copy, and the things you use together sat far apart.

## Principles
- **One screen, no scrolling** on a laptop: things you use together sit together.
- **Show, don't explain.** Short labels; guidance appears only in empty states
  and tooltips, at the moment it's needed.
- **Context, not modes.** Controls follow what's selected: a footage clip shows
  framing for footage, a photo clip shows the photo's framing.
- **Nothing is lost** on a reload or restart (Dive In remembers the session).

## Shared shell
One top bar on both pages: the DFI mark, a The Dig / Dive In switch, the
app's status, and that page's main actions on the right. Problems and notes
pop up as messages near the top, not in a box at the bottom of a panel.

## Dive In: an editor
- **Left, Project:** mix, footage folder, photo, artist and episode.
- **Middle, Viewer:** a 4:5 preview of whatever is under the playhead, with
  play/pause and previous/next clip. Above it, the clip under the playhead:
  its times, Footage/Photo, delete.
- **Right, Style:** the footage look, the graphics (colour, rings, twitch),
  advanced tuning.
- **Bottom, Timeline:** the whole mix, a close-up with a playhead.
  Click to move the playhead (the viewer shows that moment: browse the
  footage anywhere, not just inside clips); double-click or "+ Clip" to add a
  clip; drag a clip to move it. Space plays and pauses.
- **Export** opens a panel: what will be made, progress, downloads and each
  footage clip's measured sync.

## The Dig: one track list
"One track" and "A whole batch" become one list (a single track is a list of
one). Each track shows its artwork as the record it'll be (click for the track's
cover, the DFI artwork or your own image), title, artist and a mini waveform to
pick the 25-second clip and listen to it. Render one track or all of them; each
row shows its own result and download.

## Nov 2026: the polish pass
- **The viewer is the video.** The Dig's right-hand side is drawn by the engine
  (record, logo, caption) and plays the exact stretch of sound the render cuts.
  The record turns only while the clip plays.
- **Nothing is lost, anywhere.** The Dig's list survives reloads and restarts,
  a reload part-way through a render picks it up, and every removal has Undo.
- **Quiet until needed.** Text looks like text until you click it; row buttons
  show on the row you're on; the status only shows when something's wrong.
- **One accent job.** Yellow means the main action or where you are, so one
  yellow button at a time: Render, then Download all once there's nothing left
  to render.
- **Shared parts** (`shared.js`, `style.css`): messages, the connection watch,
  segmented controls, sliders, focus ring. Motion is 120 to 280ms, only for
  feedback, and respects "reduce motion".
