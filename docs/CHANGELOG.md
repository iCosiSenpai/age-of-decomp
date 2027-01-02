# Changelog

What changes for players in each version. The GitHub release notes are copied from here. Every fix that answers a
report names who reported it: thank you all for testing and writing in.

**Not tested here:** I have no Linux PC, no SteamOS device, no AMD Radeon graphics card and no PlayStation
controller, so I cannot see whether Age of Decomp really works with them. For those I count on your tests and your
logs to find and fix problems: please report what you see, with the newest `game-*.log`. Every release's notes say so.

## 0.4.10 (unreleased)

**Please rebuild the game after this update** (*Rebuild the game* on the Play page; your saves and settings stay): most of it
is in the game itself.

### Play
- At 90 and 120 FPS, characters who walk a way the game gives them no longer stop and start. In a third of the pictures at 90
  FPS, and in half of them at 120, the game worked out a step of no length for them. Thanks to wd3dmlys (#200), who saw that
  people move in jerks above 60 FPS while the enemies don't.

### Photo mode
- A free camera for battles and for the scenes the game draws itself: F9, or *Photo mode* on the *Game* page of the menu in the
  game. The game stands still and the hearts, the minimap and the names go away. Move and look around with the controls you
  play with, on the keyboard layout you set. ZL and ZR go down and up, L and R change the speed, the D-pad changes the field
  of view, X goes one picture on, Y hides the help, the button that confirms in menus lets the game run or stops it, and the one
  that goes back leaves. Thanks to tomiii511 for writing
  it out so clearly (#192). The character in the + menu does not have it yet.

### Speed
- Crowded battles ask less of the processor. The game gives each texture a new number at nearly every draw, up to 3,000
  times in a frame, and Age of Decomp took each of them for a new texture and looked everything about it up again. Now it
  knows them again. Together with some smaller savings, preparing a draw for the graphics card takes a third to two fifths
  less time. In the most crowded moments of The Battle of Hyrule Castle, held to six of my processor's slow cores, that is
  86 frames a second instead of 62. Your numbers will differ: it helps where the processor is the limit ("bound: cpu" in
  the log). Thanks to RArasyah (#154), to a player on RecompLauncher (2026-12-27) and to Chobie on Discord, whose reports
  and logs showed where the time went.

- Fewer single long frames when the processor is busy, on Windows above all. While the game moved one of its threads aside,
  all the others could stand still, for up to a tenth of a second in a test here; now it is a few thousandths. An important
  thread also no longer waits for an unrelated one. The log says what a slow frame was spent on.
- Linux PCs with more than 64 processor threads: the game is no longer held to the first 64.

### Picture
- With *Draw on a second thread* on (in the game's menu "GPU frame prep on its own thread"; off by default), some frames
  were drawn with data the game had already written for the next one, and what they drew flickered: up to 5 of 300 frames
  in the last battle here, up to 12 in another one. Thanks to ApArtGirlBrock (#195), whose log of the flickering red glow
  in the last battle had the option on. The glow also flickers with it off, so the cause there is another one, and I'm
  still looking for it.
- AMD FSR: characters who stand still flicker less, at the edges of shadows above all. In a test here it was three times as
  much as it should be. FSR also gets its depth picture described as what it is now: before, a Radeon card could read it
  wrongly. Thanks to Ronitah100 (#199), who saw the shadows flicker on an RX 7600 XT and marked where. I have no Radeon to
  see whether that was all of it.
- Three mistakes that could show an old picture in the place of a new one, or a scrambled one, after hours of play. Thanks
  to wd3dmlys (#200), who saw wrong portraits after two to three hours. I couldn't make that happen here, so I can't say
  for sure that it was this.

### Sound
- Linux with PipeWire: the sound no longer has holes. The game has 20 ms of sound ready and fills every buffer it gets back
  at once. PipeWire takes more than that in one go, so the game got several back together and filled what it had no sound
  for with silence: about 900 holes a minute in a test here, and none now. Longer buffers made it worse, and 0.4.9's fix
  could not help. On Windows it makes the sound steadier when the processor is busy. The log now counts such holes. Thanks
  to Ssk372 (#193), who measured exactly when it happens, tested 0.4.9 and wrote that it still stuttered. I have no Linux
  PC with a headset to hear it.
- *Audio output*, new on the launcher's Audio page and in the menu: choose the speakers or headphones the game plays on.
  Automatic follows your system, as before. In the menu it changes while you play. If the one you chose is switched off,
  the sound goes on on the system's output and comes back when it is there again. Thanks to Jay on Discord, whose game went
  from the headphones to the speakers by itself.

### Controllers
- *DualSense haptics*, new and off until you turn it on (Controls, in the launcher and in the menu): the DualSense plays each
  vibration with the pitch the game gives it, as the console's controllers do, instead of with two plain motors. By cable and
  by Bluetooth. I have no DualSense, so this is made from the work of Three-Dola, whose
  [RenHDrum](https://github.com/trzz1214/RenHDrum) was tuned on one, and tried here only with stand-ins: please tell me how
  it feels. Thanks to the player on Reddit who asked for it, and to vink2212 (Alano6678/hwaoi-recomp#28).

### In-game menu
- The buttons that confirm, go back and open the menu can no longer be left without a button on the controller. One press
  of X on the wrong line was enough, and with only a controller there was no way back.
- A colour profile chosen in the launcher shows its real values in the menu, and changing one value keeps the others.
- The menu works again after you close it while it waits for a button to assign.
- The game's language: every language the launcher has, English (UK) and Français (Canada) among them.
- When AMD FSR can't be downloaded the menu says so, and choosing it again tries once more.
- *Graphics pipeline library* can go back to Automatic, and *Draws skipped while a pipeline builds* can be changed.

### Achievements
- 65 achievements for players who start the game from RecompLauncher with its achievements on: the story, challenges, quests,
  characters and the game's own records. What your save has done already is taken over. They count from a RecompLauncher
  version that reads a game's list from its release; without one, nothing changes. With a cheat on they count as Casual.
  Thanks to pguilhon for asking and for a whole list to start from (#196).

### Launcher
- The launcher speaks Russian: *System → Language → Русский*, or *Automatic* on a Russian desktop. The menu in the game
  already did. I don't speak Russian, so if something reads wrong, please tell me. Thanks to gogihorsy-dev for asking
  and for going through every page of it (#204).
- The game's log begins with the version that built the game, and settings that your built game doesn't know yet are marked
  "rebuild". When your game was built by an older version, *Rebuild the game* is the first button on the Play page, with
  *Play* beside it, and goes straight there. Thanks to n8vchr28zb-ops (#201), whose log came from launcher 0.4.9 and a game
  built before 0.4.0, which nothing had said.
- With a controller: the selected control stays visible after you used the mouse, up and down no longer skip *Fullscreen*,
  *Mute in the background* and *Motion controls*, and LB and RB stay on the page they open.
- *Portable*: the game is found again after you move or rename Age of Decomp's folder, or when the drive gets another
  letter.
- The setup says at once when a folder is not empty, and the game you already have stays in the launcher.
- The launcher no longer forgets your game when its settings file was locked or damaged, or when it was open twice.
- *Restore defaults* in Controls also restores the buttons you changed.
- Closing the launcher during an update no longer leaves the download behind.

### Setup
- If the PC lost its power or froze right after a setup, the game could stay broken although every later setup called it
  finished. The next setup now finds that and repairs it.
- A DLC file that went missing or was damaged comes back when you run the setup again. Before, the game asked you to
  install the DLC again, and the setup did nothing.
- When your game file and a separate DLC file hold the same DLC, the newest version is used, and it is no longer copied
  again at every setup.
- An antivirus or sync program that holds a file for a moment is less likely to stop the setup.
- The Linux version has the licence texts of .NET and of seven libraries that were missing, and both versions have those of
  three libraries of the shader translator.

## 0.4.9 (2026-12-31)

### Picture
- On a screen wider than 16:9 the story's films keep their shape: they are shown in the middle, with black at both sides,
  instead of pulled apart over the whole width. Thanks to tsupin (#194), who reported it with a picture at 7680x2160, and
  to a player on RecompLauncher (2026-12-27), who saw it at 21:9.
- A draw that differed from the one before it only in a buffer of numbers it reads could get the buffer of the draw
  before. Found while looking for the flickering of the red glow in the last battle that ApArtGirlBrock reported (#195);
  that report stays open, because I could not show that this was its cause.

### Speed
- The game's large picture of letters went to the graphics card whole in every frame, 6 MiB each time, although only a few
  lines of it had changed. Now only the changed lines go: between a fifth and a tenth of the data in a battle and in the
  menus here, and a fifth of the processor's time for it. It helps most where the processor is the limit or the graphics
  card has few PCIe lanes. Found in the logs of RArasyah (#154) and of a player on RecompLauncher (2026-12-27), thank you
  both.

### Sound
- On Linux with PipeWire the sound no longer breaks off when the system takes it in larger blocks than the game asks for,
  as with many USB and wireless headsets. The game now sees how much is taken at once and keeps that much ready. I tried
  it with a real PipeWire, though not with a headset: with a busy processor and a system block of 2048 samples the sound
  broke off 83 times in 13 seconds before, and not once now. Thanks to Ssk372 (#193), whose measurements led there.
- Changing from a 5.1 receiver to headphones while the game runs no longer makes the game play at a third of its loudness
  until the next start.

### Cheats
- Two new ones on the launcher's Game page: *More materials* and *More experience*, each 2, 5 or 10 times what you get.
  Both are off by default. Thanks to RArasyah (#189), to MyMourningPP on Discord and to a player on RecompLauncher
  (2026-12-13), who asked for them.

### Launcher
- System has a *Folders* card: where the game, its saves and the launcher's data are, how much space they take, and a
  button to open each. *Move the game…* takes the built game, with its saves, settings and mods, to another folder or
  drive; the old folder goes only when the copy is complete. The next setup after a move compiles the game's code once
  more. Thanks to Peachyboowu and Sinukwan (#188) and to Jay (TheBlueJay74) on Discord, who asked for it. RecompLauncher
  has its own way to move a game, so the button is not shown there.
- A new *Portable* switch in System: the launcher keeps its settings, logs and NVIDIA's files next to the program. Thanks
  to fuhuan416 (#191), who asked for it.
- Choosing another game folder several times no longer makes the launcher forget the one with your save, and pressing Build
  while the game runs, or during an update or a build, no longer changes the game folder.
- When a build fails or is stopped while you are on another page, Setup now opens on the reason.
- On Linux the launcher tells you when a new version is out and opens its download page. Under RecompLauncher it says that
  RecompLauncher installs the updates.
- On a Steam Deck, or with *Device profile* on Steam Deck, the settings pages show the values the game really uses there.
- On Linux an RTX card is no longer told that it is the wrong card for DLSS: the page says that DLSS is only used on
  Windows, and *Screen sync* stays available.
- A link that cannot be opened now says why.

### Setup
- A file that a power cut damaged while the game was being built is now found and made again. Before, every later setup
  failed until the game folder was deleted.
- A virus scanner that holds one of the setup's notes no longer makes a finished setup fail, and with a full disk the
  setup says so instead of showing another error.

### RecompLauncher
- After an update that changes nothing in the game, RecompLauncher no longer takes the check of the finished game for a
  build.

## 0.4.8 (2026-12-26)

### Launcher
- The Discord button in the launcher's bottom bar stands out now: it is in Discord's colour, with Discord's logo, and a
  light crosses it every few seconds (not when the system is set to show fewer animations). Home has a card for Senpai's
  Clubroom, the project's Discord server, and when the game ends with an error its card has an "Ask for help on Discord"
  button next to the logs. The invite is in every release's notes too. Thanks to Jay (TheBlueJay74), who asked on
  Discord for the invite to be easier to see.
- With the system set to show fewer animations, the light that moves along the launcher's progress bars stops too.

### Updates
- An update that changes only the engine now compiles nothing: the engine comes ready-made in the download, and the
  setup only puts the game together with it again, which took 7 seconds on the PC where it was tried instead of
  compiling 134 of the engine's files. The few files that hold your own copy of the game are still compiled on your PC,
  so the download carries nothing taken from the game.
- The first setup after this update translates the game's code once more, because the translator itself changed (about
  half a minute on a fast PC, longer on a handheld); it compiles none of the game's code again. The updates after it are
  the shorter ones described here.
- The setup after an update no longer reads again the files in the game's folder that did not change, the compiler, the
  engine's sources and the game's generated code: that took more than a minute when the PC had not read them lately.
  An update that brings new libraries (SDL, Vulkan, zstd) no longer compiles the whole game again, only the engine's
  part. An update that changes the game fixes Age of Decomp makes in the game's code translates and compiles again only
  the parts those fixes touch: about 4 seconds instead of 30 on the PC where it was tried. Thanks to RArasyah (#154), who
  asked whether updates could rebuild less.

### RecompLauncher
- The game's page on RecompLauncher can show Straight to Game: Age of Decomp now tells RecompLauncher that Play
  goes straight into the game, without the launcher's window in between, as it always did.

## 0.4.7 (2026-12-25)

### Launcher and the in-game menu
- The launcher's bottom bar says who makes Age of Decomp, iCosiSenpai, and has buttons for the project's GitHub page,
  Senpai's Clubroom on Discord and the Buy Me a Coffee page. The in-game menu shows the same addresses at the bottom of
  its left column, as text, so that nothing takes you out of the game.
- In the in-game menu, the two buttons that change the tab no longer run over the title at the top of the left column.
  It happened with a controller the game does not recognise as an Xbox, PlayStation or Nintendo one: the menu named its
  shoulder buttons in long words ("Left bumper"), and they are LB and RB there now, as in the game's own button
  pictures. Buttons with long names, such as the D-pad when the tab buttons are moved there, now leave the title out
  and are drawn a little smaller when needed.

### Picture
- A new choice for *Fit to the window* (*Scaling to the window* in the in-game menu): Lanczos. When the window is larger
  than the game resolution, it scales the picture sharply, without light or dark halos along edges and without FSR's
  added sharpening. Thanks to Jay (TheBlueJay74), who asked for it on Discord.
- AMD FSR's two files now come with the Windows release and are put next to the game before it starts, so neither the
  launcher nor the game downloads them from GitHub any more, and nothing is downloaded when RecompLauncher starts the
  game, as its guide now asks. Thanks to a player on RecompLauncher (2026-12-06), who reported that the download failed
  for them and FSR stayed off.

### Speed
- In the Knight Construct sky battles of chapter 3 (*The Behemoth in the Crater*), for about seven seconds over the
  lava, the game fell to 8 to 13 FPS. There the game writes into a block of 400 MB of graphics memory every frame, and
  all of it came back from the graphics card and was sent to it again a frame later, 400 MB each way. Now nothing goes
  to the card again, and only the parts of the block that changed come back from it, about 1 % a frame. On an RTX
  5070 Ti at 720p those frames now keep the frame rate (33 ms each at the test's 30 FPS, instead of 77 ms), with the
  graphics card busy 4 to 5 ms a frame instead of 26 to 39; the first of them still takes about a tenth of a second.
  The frames before and after send about half as much to the card as before. Thanks to RhonDhave01 (#167) for the
  report and the logs.

### Smoothness
- With *Screen sync* on *Fast* at 60 FPS on a 60 Hz monitor, 1 to 3 pictures in 100 were never shown and the one
  before stayed on screen for two refreshes, so cutscenes and walking did not look like a steady 60: each picture went
  to the screen as soon as it was made, at a different point of each refresh. Now the pictures go out on the monitor's
  refreshes, each 2 ms before its own (also 30 FPS at 60 Hz and 60 FPS at 120 Hz; on Windows). In the same scenes here
  none was lost. A picture the game makes too late still stays one refresh longer, so the frame counter can read about
  59.5 where it read 60. *V-Sync* works as before. Thanks to RArasyah (#154) for describing where it showed.

### Graphics memory
- On a PC with little of Windows' memory to spare, the game no longer copies 4.7 GB of its graphics memory to the card
  while it loads only to drop that copy a second later: it makes the smaller copy, of the parts in use, at once. For
  that second Windows had well under 1 GB of memory left for every program, and could enlarge its page file. Tried here
  on an RTX 5070 Ti with Windows' free memory held at 5.4 GB.

## 0.4.6 (2026-12-25)

### Starting and setting up
- The game could stay on a black screen for ever while it loaded, before the title or a menu, with the sound still
  running. It happened when a loading ended faster than the game expected, mostly on a busy PC: the game then wiped its
  own "finished" and went on waiting for it. It keeps it now.
- On Windows 10 without its later updates the program that translates the game's shaders could not start: the game ran,
  with sound, and had no picture. It starts there now, and so does the Bluetooth helper for Switch 2 controllers. The
  setup tries the translator out before and after the build: if something else stops it, an antivirus for example, the
  setup says so instead of handing over a game without a picture. Not tried on such a Windows here.
- If the game runs but its picture stays black, it now says so in the picture and in the window's title, with the reason
  where it knows it and what you can do. The log has the numbers, your system and the overlays of other programs.
- When the program that translates the shaders stops, hangs or is blocked for a while, the game tries again by itself and
  what was missing appears. Before, it stayed missing until the next start, and on Linux the game could close without a
  word.
- On Windows, a game closed at the very moment it started that program no longer leaves it behind, asleep for good.
- The game no longer hangs now and then while it closes: one of its own file workers could miss the order to stop.

  Thanks to killbox and Meier420 on RecompLauncher and to shakecin (#147) for reporting black screens. Whether one of
  these was the cause on their PCs is still open: if yours stays black, the log now says why.
- Moving your `.nup` to another folder or drive no longer makes the setup build 8.5 GB of game data again, which needed
  16 GB of free space and stopped the game from starting until there was room. The launcher asked for 25 GB even then:
  now 2 GB are enough for a game that is already built. A setup stopped halfway no longer leaves 8.5 GB behind at every
  try.
- After a power cut during a setup, the next one goes on by itself. And when a setup fails it says why, in plain words:
  a full disk with the space that is missing, too little memory, or the first error.
- A setting changed while the game is being built stays as you set it.
- On Windows 11 the game keeps its pace while its window is minimised or covered: Windows made its short waits 15 ms long
  there.
- The first session after a build no longer waits for a small file to be written after each game file it opens.
- On Linux, a game folder on an exFAT drive no longer compiles the whole game again at every setup, and folder names with
  characters such as ( or & work. Checked with the tests, not on a Linux PC here.

### Your saves
- When the game cannot save, because the disk is full or another program blocks the save folder, it says so in the
  picture, keeps trying, and tells you when your progress is saved. Before, it went on as if it had saved.
- A game that stops on an error finishes the save it is writing first, and a leftover file that cannot be deleted no
  longer stops the start.
- A save you put back from a copy stays: leftovers in the save folder no longer take its place at the next start.
- The game no longer runs twice on the same saves: the second one says so and closes.

### Picture and sound
- DLSS and FSR below the output's resolution show sharper textures: the game chose them for the smaller picture. They
  start clean after a cut in a film instead of blending in the scene before, and come back by themselves after an error.
  The menu says when they are not running.
- FSR no longer stays off after its first download.
- With FSR 3 characters, enemies and their names are no longer cut into stripes and specks while the camera stands
  still. Seen here with AMD's own library on an NVIDIA card, not on a Radeon. FSR 4 is as it was.
- When the graphics driver stops, the game says so and closes with your last save kept. A short lack of memory no longer
  ends it, and a picture that stood still for good after a driver reset comes back.
- A new setting on Windows, *Exclusive full screen*: whether the graphics driver may take the whole screen when the game
  is in full screen. Thanks to ApArtGirlBrock (#145), whose report of the driver stopping at Alt+Tab is still open.
- Sound starts when you switch on a headset after the game.
- On Intel graphics on Windows (Intel Arc cards and the Arc and Intel Graphics built into Core Ultra processors) the
  world is no longer tinted blue in battles and on the map: the sky drawn into the light the game takes from its
  surroundings came out with far too much blue, and every lit surface took it. The game's shaders now treat the
  smallest numbers as the console's graphics chip does. Found and checked on the Intel graphics of a Core Ultra 7 265K;
  NVIDIA cards draw as before, and AMD cards are left as they are.

### Graphics memory
- Handhelds and PCs with an AMD integrated graphics card on Windows: the game no longer keeps a second copy of its 4.6 GB
  of graphics data in memory. Not tried on such a PC here.
- Linux with a kernel older than 6.7: the game no longer copies all of its graphics data again for every picture, and
  where the graphics driver takes no buffer over 4 GB it has a picture now. It says that a newer kernel is faster.
  Tried here in WSL (kernel 6.6, a software graphics driver), not on a Linux PC with a graphics card.
- When graphics memory runs short the game goes on in cases where it ended or stood still. What finds no memory is left
  out of that picture and tried again.

### Wide screens (21:9 and 32:9)
- Menus opened over the game, as the pause menu and the abilities in battle, show the game blurred behind them over the
  whole width: it was squeezed into the middle, with black at both sides. The bars, the stars of the system menus, the
  shops, the aside quests and the gallery reach the edges too, and the dark strip behind the abilities no longer ends in
  the middle of the row. Thanks to SCZeag (#139).

### Speed
- On a PC or handheld whose processor does not manage 60 steps of the game a second, everything played in slow motion: at
  36 a second at 60 % of the speed. The steps get longer there now, and the game keeps its normal speed down to 30 a
  second. Where it reaches 60 nothing changes. Thanks to lurmirari (#155), whose log and description from a Steam Deck
  showed it, and to 6633and6633, who had reported it before (#92). Checked with the tests, not on a Steam Deck here.
- 90 and 120 FPS, chosen while you play, start at once: the game no longer needs a restart for them.
- Fewer short stops the first time you play a Challenges battle. The shaders the game is known to use, which it prepares
  while it loads, now also come from 23 Challenges battles of every level group, not only from the story's missions. In
  four of them, started as on a first day, the stops while playing went from six (34 to 87 ms each) to one of 3 ms.
  Measured on an NVIDIA card, not on a Radeon. Thanks to a player on RecompLauncher whose report of 2026-12-04 from an
  RX 9070 XT asked for a smoother game.

### Two players
- Two new choices for the split screen, both off as on the console: up to 60 FPS instead of 30, and as many enemies at
  once as with one player. A PC that does not reach 60 there still plays at full speed. Thanks to ThePlebacus (#140).
- A gamepad that disconnects gets its player back when it returns, and the other player keeps theirs. Thanks to
  FredericVincent0 (#153). Checked with the tests, not with a DualSense on Linux here.
- With DLSS or FSR each player's half of the split screen is upscaled by itself. Up to 0.4.5 the second player's half
  followed the first player's camera, and at native quality the two halves took each other's last picture. NVIDIA's
  frame generation rests while two play.
- When you choose two players with only one device connected, the game says what is missing.

### Controllers and the in-game menu
- The game no longer stops for a moment when a mouse, a headset or any other device is plugged in or out, and its start
  no longer waits for a gamepad's driver.
- A Steam Deck's buttons, Steam Controllers and the HORIPAD for Steam have their right names, and the bottom button
  confirms in menus. Checked with the tests, not with these devices here.
- A gamepad chosen for a player is found again when you switch it between cable and Bluetooth.
- The menu and the launcher mark "restart" only for settings you changed since the game started. Thanks to TheBlueJay74
  (#152).
- Descriptions in the menu are no longer cut, also in small windows and with large text.

### Launcher
- It tells you how the game ended when you did not close it yourself, on every page, with the reason from the log and a
  button to open the logs. More kinds of crash leave their reason in the log, and a start that stands still for three
  minutes says where. Thanks to Delirium66 (#149), whose game closed without a word: the cause there is still open.
- A game that never opens its window can be stopped from the launcher, and "Close the launcher when the game starts" no
  longer leaves the game behind other windows without controllers.
- AMD FSR is downloaded before the game starts, with its progress shown, and a slow or blocked connection no longer holds
  the start.
- The launcher's own updates on Windows no longer fail because its Bluetooth helper is still closing (from the update
  after this one).
- It uses the proxy set in Windows. Its messages are now in Italian and Chinese too.
- RecompLauncher says which button to press when the game is not built or your `.nup` is missing.

### Thank you
This version comes from your reports, logs and videos. Thank you SCZeag, ThePlebacus, ApArtGirlBrock, 1zuishuai,
shakecin, ivanproff, Delirium66, TristanPerrotEpita, TheBlueJay74, FredericVincent0, RArasyah, lurmirari, 6633and6633,
killbox, Meier420 and the players who write on RecompLauncher. And thank you ivanproff and supermahars for warning
everybody about a command to paste that was malware.

## 0.4.5 (2026-12-14)

### Fewer and shorter stops
- The small, regular stutters in battles. They had nothing to do with the PC's power: three jobs the game does on the side
  kept it waiting.
  - Four times a second it packs old drawing lists to save RAM, and everything else had to wait until it was done: one
    picture in 15 or 16 stood still for 50 to 155 ms while that went on.
  - When the game wrote into memory that had not changed for a while, it asked Windows about that memory first, and Windows
    went through several GB to answer: about 11 ms each time, often enough to miss a picture. It now keeps its own note.
    The game also starts faster: the title came after about 58 seconds here instead of 70.
  - Every two minutes or so it gave the drawing lists of those minutes back to Windows, all at once: 175 ms.

  The same battle at 3840x2160 with DLSS *Quality* on an RTX 5070 Ti: 34 pictures of 50 ms or more in two and a half
  minutes before, the longest 150 ms; none in five and a half minutes now, the longest 30 ms, at 60.0 FPS. One picture is
  still about 12 ms late when a certain attack begins; I am looking into it. The logs of other players show the same
  stops: thanks to flo-57 (#105) and supermahars (#99).
- The first battle of a session no longer stops for the converter of a kind of drawing that only battles use: on a PC
  with its memory full one picture stood still for 0.8 seconds there. It is now made while the game starts. Thanks to
  supermahars (#99).
- The first time a move or an effect is seen, the game no longer stands still for long while its shaders are made.
  A shader is a small program for the graphics card, and each has to be translated for the PC before the game can draw
  with it. That takes milliseconds, but the wait around it was much longer, up to seconds for each:
  - The translation ran at low priority, also while the picture waited for it. Next to another busy program, such as a
    recorder that encodes on the processor, it hardly got a turn: 2.4 to 10 seconds a shader in a test here, 0.04 to
    0.2 with this version.
  - Each shader waited until its files were safely on the disk: 7 ms on a free NVMe disk here, up to 2 seconds while
    another program was writing to it. The files are now written on the side.
  - The first one of a session also waited for the translator to start, a quarter of a second. It is ready beforehand.
  - Many shaders prepared while the game loads were translated a second time in the battle, with the same result,
    because the game described one of their textures in another way. They are recognised now.
  - The game now looks ahead: when it has listed the drawing of a frame, the shaders that are new in it are made on
    several threads before that frame is drawn, instead of one after the other while it waits.
  - At 1920x1080 and 2560x1440 the game's shadow map was taken for the picture itself, so new effects waited in places
    where they can appear a frame or two later instead; and a limit of a quarter of a second a frame for such waits did
    not cover effects drawn at a quarter of a 1920x1080 picture.

  Thanks to a player on RecompLauncher with an RX 9070 GRE, whose log showed one picture standing for 22.5 seconds
  (2026-12-13), and to lustrousdragon, whose log and video showed the pause at *Resonate* (#129).
- Most of those shaders are now ready before you see them, also at the first start after an update. The game has 15,000
  and a battle needs a few hundred, but nothing said which. I let it record them in every story mission, and Age of
  Decomp carries that list now: numbers that name the shaders, nothing of the game itself. While the title screen loads,
  they are made from your own copy of the game. At a first start with nothing kept from before, the pictures of the way
  from the title into a battle and of its first minutes waited 53 times for a shader here, 2.4 seconds in all; now they
  do not wait once.
- *Resonate* in the Depths: when an emblem lights up, streaks of light run across it for about a second and a half. The
  game stopped just then, and all that was left of them was one glaring picture. It took 2.8 seconds here, for one very
  large shader that was prepared for another kind of data than it got. It is one of nine like that, and all nine are
  prepared the right way now. Thanks to lustrousdragon (#129).

### Graphics
- The characters in the menus have their own colours again. Where the menus show them in 3D, as in the Plus menu, they
  were washed out, and what glows on them had a stain of light with a hard edge around it. At the game's own 1600x900 the
  menu shows a second picture it makes for that, and at every other resolution it read the first one without turning its
  colours back. It needs the game built again by this version. Thanks to Kikotsu (#98) and to a player on RecompLauncher
  with a GTX 1070 Ti (2026-12-14).
- The lamps the characters carry light up dark caves on Radeon RX 7000 and 9000 cards too. They made no light at all, so
  the Depths were nearly black. The game makes each lamp as a small effect on the graphics card, and AMD's driver
  compiles the program that ages those effects with a mistake: it looks up a lamp's lifetime in the wrong place, finds
  zero and puts the lamp out in its first picture. The mistake is in the compiler AMD's driver is built with (LLVM, where
  it was corrected in August). Age of Decomp now writes that step in a way the compiler gets right. I have no Radeon: I
  ran AMD's compiled code step by step here against the results of an NVIDIA card. Before, the lamps went out; now every
  step is the same. Thanks to youcia190 and heremoanaa for their logs and tests (#81), and to a player on RecompLauncher
  with an RX 9070 GRE.
- With *Performance overlay* on, the game could stop with code 70 a few seconds after
  its start. At its 120th picture it prepares its own menu, and it threw away the memory the overlay was being drawn
  from, sometimes while the graphics card was still reading it. An RX 6750 XT stopped there in two of four starts. That
  memory is now made before the first picture and never taken away while it is in use. The mistake was in every version
  since 0.4.0. Thanks to ApArtGirlBrock, whose four logs showed it (#71). I checked it on an NVIDIA card; I have no
  Radeon.
- AMD Radeon cards on a PC with 16 GB of RAM: AMD's driver takes at most 2 GB of memory at a time, so the game shared its
  4.6 GB of graphics data with the card in overlapping pieces, and the overlap made it count as 7.7 GB. A PC with 16 GB
  lets the card use about 8 GB in all, so the driver refused the last piece and the game fell back to a slow way that
  also took 4.7 GB more RAM: 16 to 35 FPS in battles on an RX 9070 GRE. The pieces now overlap much less when memory is
  short and count as 5.2 GB. Thanks to a player on RecompLauncher for the log (2026-12-13). Not tried on a Radeon.
- With DLSS, a turning camera no longer leaves copies of Zelda, of the people around her and of plants behind in dark
  places. In a dark cave the game brightens its picture about 2,500 times before it shows it, and nothing told DLSS
  so: to DLSS the scene was too dark for those copies to matter, and it kept them. It now gets the brightness the game
  itself uses. With *Quality*, *Balanced* and *Performance* the copies were fainter (doubled spears and plants, an outline
  around a head): there DLSS took the picture's colours for another kind than they are. In the cave of the first mission
  at 5120x1440, DLAA and *Quality* showed them before and show none now; FSR had none there. Thanks to lustrousdragon,
  whose video showed it (#128).
- Linux: the game needs several GB less RAM. Linux cannot share the game's 4.6 GB block of graphics data with the
  graphics card, so the game kept a second copy of it for the card in system memory, and one more in video memory. The
  second copy is gone: the card gets the pages the game writes, about 5 MB a frame in a battle. With the memory laid
  out as on Linux, the same battle on my Windows PC had 6.5 GB of RAM in use instead of 14.8. Thanks to supermahars,
  whose logs showed 16 GB of RAM full (#99). It needs Linux 6.7 or newer, as the copy in video memory did before. Its
  memory code passed its checks on Linux 7.0 with a software graphics card; the game itself I only started here up to its
  first menu, on an older Linux that cannot use this.
- Steam Deck and other Linux machines with an integrated graphics chip: *Automatic* for *Memory for the game's graphics
  data* keeps the parts of that block the game is using in small pages, as *Video memory* does, instead of having the
  chip read a copy of the whole block. In two logs of a Steam Deck at the same load the chip took 51 to 113 ms a frame
  with the first and 17 to 30 ms with the second. The game also asks the system far less often which parts of the block
  have changed, which took 31 to 64 ms of each frame there with *Automatic* and *System memory*. Thanks to 6633and6633
  (#92). Not tried on a Steam Deck.

### Movies
- New setting *Smoother movies*, off as long as you do not turn it on. The story's movies have 30 pictures a second, so
  next to the game's 60 they looked jerky. With it on, the game works out one more picture between each two: it follows
  where every part of the picture goes and draws it halfway there. Speed and sound stay the same, and where the scene
  changes nothing is added. It takes about 6 ms of the processor for each picture here; where a processor has no time
  for that, the movie plays as it is. Seen here in the opening's movies: 60 different pictures a second, none dropped.
  Thanks to supermahars (#36).
- Also with the setting off a movie now shows all its pictures. A few were left out to keep time with the sound, 7 of
  3,000 in the opening here, and the game looks after that itself.

### Setup
- A copy of the game that is damaged, or was not copied to its end, is found by the setup. The setup read only the list at
  the start of the .nup, so the game played until it needed a file from the missing part and then closed with code 70,
  hours later. The end of the copy is now checked before anything is built, in less than a second on an SSD, and all the
  rest while the game is being built. If something is wrong the setup stops and says so, with how many MB are missing.
  The game's own message says the same now; it said that the .nup had changed. Thanks to flo-57, whose game closed at
  the last hit on Miasgayla: the last 214 MB of the .nup were empty (#105).
- A movie from the damaged part of a .nup no longer closes the game: it plays as far as it goes, and the game goes on
  after it. The log says which file to copy again. Any other damaged file still stops the game, with its name.

### Ultrawide (21:9 and 32:9)
- The enlarged minimap (left stick click) shows the dots again, your own and the enemies'. On a screen wider than 16:9
  they were drawn to the left of it and cut off. Seen right here at 3440x1440 and at 5120x1440, with *HUD position* at
  both values. Thanks to SCZeag (#136).
- New game resolution 5120 x 2160 (21:9). *Automatic* takes it on a screen of that size when the graphics card has 24 GB,
  and 3840 x 1600 with 16 GB. In a mission here it ran at 60 FPS on an RTX 5070 Ti, with and without upscaling, and used
  8.6 and 12 GB of video memory. Asked for by PandaChung (#68) and by a player on
  RecompLauncher.
- The world map's stone frame stands at the edges of the screen, with the glow, the falling letters and the strip that
  changes the map's layer; the green bars above and below are as wide as the screen. It stayed around the 16:9 middle
  while the map filled the picture. The names, the cards and the button guide stay in the middle.
- The map no longer shows at both sides of a shop or of the device dispenser: the sides are black, as beside a movie.
  The game draws the map behind those pictures, where a 16:9 screen never shows it. Seen here in the armoury; my save
  does not reach the dispenser yet, whose picture is handled in the same way.
- The screen of preparations before a battle: the bars above and below and the shade on the left go to the edges of the
  screen, as its scene does, and so do the bars of the shops. The band of a tutorial there is as wide; I could not see that
  one here, my save has no tutorials left.
- The shade behind the map's lists no longer begins with a line down the map.
- All of these need the game to be built again. Thanks to lustrousdragon for the screenshots (#104).

### Launcher
- *Screen sync* says that V-Sync is used where the graphics driver has no *Fast*, as AMD's on Windows; only the game's own
  menu said so. Thanks to a player on RecompLauncher with an RX 9070 GRE.

### Thank you
This version comes from your reports, logs, videos and tests. Thank you flo-57, supermahars, lustrousdragon,
ApArtGirlBrock, 6633and6633, Kikotsu, RTFerraz, youcia190, heremoanaa, SCZeag, PandaChung, n8vchr28zb-ops, calamitousage and Ostarion77, the
players who write on RecompLauncher, and the one who sent me a finished save: the shaders of every mission come from it.

## 0.4.4 (2026-12-13)

### Game
- The picture no longer stops for good while the sound goes on. The game's threads share six console cores, and a
  thread that waits for one may interrupt the thread that holds it. Windows drops such an interruption without a word
  when it lands while the other thread is in the middle of a memory fault, and that thread could then never be
  interrupted again. When it later waited in a loop for the thread that shows the frames, while that one waited for its
  core, both waited for ever. An interruption is no longer sent in the middle of a fault, and one that gets lost is sent
  again. With *Thread hand-over* at Off or Light nothing interrupted such a loop at all: now a thread that has waited a
  tenth of a second does. A test now runs those two threads: with 0.4.3's code they stopped within seconds each time, in
  the state two players' logs show (an RTX 3070 Laptop and an RX 9070 GRE), and with this version they go on. The
  game itself was not seen to stop here: if yours still does, please send the new log. Thanks to those two players on
  RecompLauncher (2026-12-06 and 2026-12-10), and to ApArtGirlBrock, whose log of a long shader build showed the same
  loop ending as it should (#71).

### Ultrawide (21:9 and 32:9)
- Enemies, allies, trees, doors and other objects no longer vanish at the sides of the picture. The game decided what
  is in view with a 16:9 view of its own, whatever the shape of the picture, so what stood past its 16:9 middle was
  left out; it now decides for the whole picture, at every field of view. Thanks to lustrousdragon, whose videos
  showed it at 32:9 (#103), to The-Gaymer, who saw it at 21:9 with a wide field of view (#85), and to a player on
  RecompLauncher.
- Menus no longer show parts of themselves a second time in the left side strip: the tutorials' list, the last row of
  the records and of the gallery, the spoils. The game keeps those parts just outside a 16:9 screen; they are now kept
  outside the wider one. Thanks to lustrousdragon for the five screenshots (#104).
- When the game fades to black, on the way into a scene for example, the sides go dark with the middle. Thanks to
  lustrousdragon (#103).

### 90 and 120 FPS
- The story no longer gets stuck at 120 FPS. In the first battle X and Y stopped working and the next scene never came, a
  boss stayed at 30 % of its health, King Rauru and Queen Sonia stood still at the start of the prologue and ran after
  Zelda much later. The game counts its time in sixtieths of a second, so at 120 only every second update carries one,
  and the events of a battle asked at each update whether the battle's clock had just moved: at a steady 120 the answer
  was yes only in the updates that had nothing to count, so their timers stood still, for minutes at a time. At 90 they
  ran at half speed. They now count every sixtieth once, at any frame rate. 30 and 60 FPS never had this and play as
  before.
- The training field fills again at 120 FPS as it does at 60. In the same 150 seconds 187 enemies appeared at 60 FPS; at
  120 it was 78 before, with the field nearly empty for half of the time, and 206 now.
- The duel with the boss who stayed at 30 % goes on again too: it was stuck there for 45 seconds under attack, and went
  on as soon as the fix was switched on. A new game at 120 FPS was played here from the opening to that boss's defeat
  and into the battle after it.
- Thanks to PandaChung (#68), jmancometh777 (#83) and The-Gaymer (#85), and to the players on RecompLauncher who
  reported it on 2026-12-06, 2026-12-11 and 2026-12-12, one of whom showed that it was gone at 60. It needs the game
  built again by this version.

### Graphics
- Radeon cards: 0.4.3 could stop with code 70 at the start, in the main menu or while a level loaded. It kept a whole
  copy of the game's 4.6 to 5.3 GB block of graphics data in video memory again, as up to 0.4.1, because I took the copy
  made of small pages of 0.4.2 for the reason of an RX 6750 XT's choppy frames. That was wrong: in the player's logs of
  0.4.3 the driver gives the game much less video memory once the whole copy is there, and in three of seven it ends up
  refusing every request, even the smallest. Radeon cards have the small pages again, with which that card played
  300,000 frames without one refusal. The choppy frames came from video memory being taken 128 MB at a time, as the player found out: on AMD's
  driver it is now always 256 MB (*Smaller video memory blocks* changes nothing there). It needs the game built again by
  this version. Thanks to ApArtGirlBrock (#71). Not tried on a Radeon here.
- The stop of up to two seconds early in the first fight is gone, on every card that keeps that block in small pages
  (Radeon, 4, 6 and 8 GB cards, GTX 10). The first attack of a certain kind took 1.3 to 3.4 GB of pages for a list of
  triangles of 6 MB, because its length was read from memory that the graphics card had not written yet; it now ends
  where the game's list ends, and in a battle the block holds about 250 MB of video memory instead of 2 GB. Thanks to
  ApArtGirlBrock (#71) and bluedart (#102), whose logs show it.
- A refused memory request no longer ends the game while the whole copy holds gigabytes, on any card: the copy is given
  back, small pages take its place and the command that got no memory runs again. The same happens before anything is
  refused, when video memory or Windows' memory has been nearly used up for a second.
- Graphics cards with 8 GB: only the parts of that block the game is using go to video memory, as on 6 GB cards. The
  whole copy left too little for the rest, and NVIDIA's frame generation turned itself off for it. Thanks to two players
  with an RTX 5060 on RecompLauncher (2026-12-07 and 2026-12-12). Not tried on an 8 GB card here.
- The game no longer starts on a graphics card that cannot run it. On a laptop with an RTX 3050 Ti and an Intel chip it
  took the Intel chip, which lacks a feature the game needs, and stopped with code 70. The chosen card was saved as a
  number in Vulkan's list, and that list can be in another order for the launcher than for the game. The card is now
  saved by its name (`gpu_name` in `hwaoi.ini`). A number saved before is read once more and becomes the name; when the
  launcher and the game read it as two different cards it cannot be trusted, and the choice goes back to Automatic. The
  game also asks every card for what it needs before it chooses one: when the chosen card cannot run it, or is not in
  the PC any more, it goes on with the best one that can, and the log says so. Before, both ended the start. The
  launcher and the in-game menu no longer list a card that cannot run the game, and the setup's check of the graphics
  card says what is missing. Thanks to a player on RecompLauncher (2026-12-06). It needs the game built again by this
  version. Not tried on such a laptop: checked here with an RTX 5070 Ti, an Intel chip and a software card that cannot
  run the game.

### Diagnostics
- When no frame comes for 20 seconds, the report in the log now begins with who holds each console core and who waits
  for one, and for how long.

## 0.4.3 (2026-12-12)

### Game
- No more pauses of several seconds the first time a movie plays after a build. The game checks every file of its data
  the first time it opens it, and it checked a movie of several hundred MB whole before the movie could start: 5.8 s
  for one on a Linux player's drive, the picture and the sound stopped meanwhile. Files of 32 MB or more are now
  checked by a thread of their own while the game already reads them; a file that fails still stops the game with the
  reason. Thanks to supermahars, whose logs and analysis showed it (#99), and to ApArtGirlBrock (#71).
- The picture no longer stops for seconds on a 4 GB graphics card when a move's effect reaches the game's large block
  of graphics data. On such a card that block gets a copy in video memory made of small pages; an effect that reached
  more of it than the room for them bound pages until the memory ran out, then dropped the pages it had just bound and
  tried again, at every draw: 3 to 4 s with the game going on behind a still picture. That effect now reads the block
  where it is at once. Thanks to bluedart, whose log showed it (#102). Not tried on a 4 GB card here: a test goes
  through that case, and a battle with the room set that small on purpose played normally.
- Radeon graphics cards copy the game's large block of graphics data to video memory whole again, as up to 0.4.1. AMD's
  drivers say they take at most 2 GB at once, so 0.4.2 split the block into parts and gave it a copy of small pages,
  and an RX 6750 XT had about twice as many frames of 50 ms or more, that copy the likely reason. Thanks to
  ApArtGirlBrock (#71). Not tried on a Radeon.
- A Radeon with 8 GB of RAM no longer stops right after a movie (staging buffer failed). When the driver refuses to
  share the large block with the card, the game keeps its own copy of it, and that copy had filled the 4 GB of system
  memory the driver gives the card; it now leaves room there and goes on in video memory the processor can reach (Smart
  Access Memory), and the transfer buffers look for room elsewhere before giving up. Thanks to Maximuslee911 (#93).
  Not tried on a Radeon.
- When Windows' memory is at 95 % of its commit limit or more, Automatic no longer counts on a page file that may
  still grow to make the 4.6 GB copy of the game's graphics data in video memory (that copy is charged to the same
  memory); it reads the data where it is, as the "System memory" choice of *Memory for the game's graphics data*
  does. A PC whose graphics card was lost during that copy, with its memory that full when it stopped, played with
  "System memory" (r3nfalcon, #94); whether Automatic now makes that choice there depends on how full the memory
  was when the game started, which its log does not show.
- When a file of the game's data fails its check, it is read again from the drive itself, past the system's file
  cache, and the game says which it was: the .nup differs on the drive (copy it again), the copy the system keeps in
  memory is damaged (restart the PC; if it comes back, test its memory), or one read went wrong (it plays on). Before,
  the second read came from the same cache and could not tell. Thanks to flo-57 (#105).
- Steam Deck and other machines in the Automatic memory mode of an integrated graphics chip: a measurement that only
  helps development ran at every frame and took 54 to 70 ms of each one on a Steam Deck; it now runs only when asked
  for (`trace = perf,mem`). Thanks to 6633and6633 (#92). Not tried on a Steam Deck.
- The infinite health cheat no longer gives a unit past the end of the battle's list its maximum health (found by this
  version's audit).

### Disk space
- The flight recorder (Diagnostics) keeps only its newest five recordings, and every start of the game deletes the
  older ones, whether the recorder is on or not. It saved up to 600 pictures every time a frame took over 100 ms, one
  recording every 10 seconds in a game that stutters, and never deleted any. Its help now says where they go. Thanks
  to a player on RecompLauncher whose game folder had reached 142 GB (2026-12-10).
- After a complete build the setup deletes what earlier setups left behind and no build reads again: stages it had set
  aside (8 GB each time the resource cache was made again), all but the newest backup of the files it replaced, and
  the shader translations of earlier shader translators. Saves, settings, mods, logs and your .nup are never touched.

### Setup
- The setup no longer stops at its first check with "Missing bundle file: source/tools/vendor/ryujinx/…". Windows' own
  "Extract all" leaves out files whose whole path is longer than 260 characters, and the package held the sources of
  the shader translator, which only the developer's PC needs, in deep folders. They are left out now (the translator
  itself and its licence are there), the longest path in the zip went from 159 to 142 characters, and a missing file
  is named with a hint to extract into a short folder such as `C:\Games\AgeOfDecomp`. Thanks to iSharKoS (#110), and
  to supermahars, who checked the zip for him.

### Sound
- On headphones and stereo speakers the game is about three times louder, as it should be. The game plays 5.1 sound,
  and on an output with fewer than six channels SDL mixed it to stereo with the front channels at 29 % (about
  -10.6 dB), so everything was quiet. It is now mixed to stereo by the game's own output as Ryujinx does: the front
  channels at full level, the centre and the rear at -3 dB. If you raised the volume to make up for it, set it back
  near 100 %. Surround speakers still get all six channels; `audio_channels = stereo` or `surround` in `hwaoi.ini`
  chooses by hand. Thanks to a player on RecompLauncher who needed the volume at 200 % (2026-12-07). Not heard here
  (this PC had no audio device during the test); the mix itself is checked by a test.

### Controls
- The in-game menu's Controls page has the battle button rows the launcher has: Special move, Dodge, Attack, Strong
  attack, Special actions, Block, L and ZR in battle, each on its own button while the menus keep theirs, the same
  for both players. Thanks to The-Gaymer (#20).

### Launcher
- **System → Folders → Mods** opens the game folder's `mods` folder, where fan translations and other mods go as
  `mods/<mod name>/romfs/…` (mods load from there since 0.4.0, and the README now says how). Thanks to verter13 for
  asking (#109).
- Stepping through the "Player 2 plays with" row no longer takes the keyboard from player 1 when it passes Keyboard:
  only the Controls page's "Use as player" buttons take a device from the other player. Player 1 no longer offers
  None, which left the game with no input at all; a None saved before becomes Automatic.
- The update check reads GitHub's newest 20 releases and never offers a pre-release, and launcher.json is read again
  after a passing read error instead of being set aside.

## 0.4.2 (2026-12-06)

### Graphics
- DLSS, DLAA, FSR 3 and 4 and NVIDIA frame generation work again. In 0.4.0 and 0.4.1 they never ran: the log said they
  were ready, but the game's own upscale of the smaller picture was shown, blurry with grainy, jagged edges, and frame
  generation added no frames. The game found the end of its 3D scene by a fingerprint of a translated shader, and
  0.4.0's shader translator changed that fingerprint; it now finds it by the game's own name of that shader, which no
  translator change moves. On this PC (RTX 5070 Ti, 2560x1440) DLSS Quality, FSR 3.1 Quality and DLSS frame generation
  2x ran again, and DLSS looks as it did in 0.3.9. FSR 4 needs a Radeon RX 9000 card and was not tried here. It needs
  the game built again by this version. Thanks to JiangYunWeiShu, who reported it and checked that 0.3.9 was fine
  (#82), and to jmancometh777, whose log showed that FSR did not run either (#83).
- Fewer long freezes the first time a move or an effect is used after an update or a new graphics driver. The game
  prepares its compute shaders when it loads them, minutes before a battle uses them, but it guessed only one of the
  two ways some of them are used: 11 of the 30 largest, which take the graphics driver up to 8 seconds each, were then
  made at the battle's first frame, one after the other (22 seconds in a test here with the driver's cache left out).
  Both ways are prepared now: of the shaders recorded in play on this PC, all 30 are prepared ahead, 19 before. Checked
  here (RTX 5070 Ti) in a story battle with the driver's cache left out: no compute shader was made at its first use
  any more, and the longest frame went from 22 seconds to a third of a second. Not tried on a Radeon. Thanks to
  The-Gaymer (#85) and jmancometh777 (#83), and to a player on RecompLauncher with an RX 9070 (2026-12-04). It needs
  the game built again by this version.
- For the first battle that stops on NVIDIA's 591 drivers in one compute shader, while 621 plays it (#64): switches
  for a test run, to learn what the old driver does with that shader. In hwaoi.ini, `cs_test = e697777647454fab` (the
  name the log's GPU breadcrumbs give it) with `cs_test_mode = noopt` (that shader built without the driver's
  optimiser), `reconverge` (built asking the driver to keep its threads together, VK_KHR_shader_maximal_reconvergence)
  or `skip` (its work left out, a test only), alone or joined with +. Without them nothing changes. Checked here (RTX
  5070 Ti, 621.47) in the training field: each mode runs, and Vulkan's validation found no error with noopt and
  reconverge together. Thanks to LeePoseidon for the runs on both drivers (#64).
- The 3D picture stayed black, with only the menus and subtitles drawn, when the graphics driver refused to share the
  game's largest block of graphics data (about 5 GB) straight from system memory (seen on an RX 6800 XT with 8 GB of RAM
  and on an Intel Arc B580). The game now keeps its own copy of that block in memory the graphics card can read, and
  keeps the two in step. Checked here (RTX 5070 Ti) by making the driver's refusal happen on purpose: the picture is
  right, and the game runs at 60 frames per second there, as it does in a normal start. Not tried on a Radeon or an Arc.
  Thanks to Maximuslee911 (#93) and to a player on RecompLauncher with an Arc B580 (2026-12-04). It needs the game
  built again by this version.
- On GeForce GTX 10 cards the game stopped with code 70 a few seconds after the logo: the graphics card was lost. The
  game shared its largest block of graphics data (about 5 GB) with the graphics driver in one piece, and kept its copy
  of that block in video memory in one piece too, both larger than the largest piece the driver says it takes: 4 GB on
  NVIDIA's drivers up to 590, as the 580 drivers of GTX 10 cards. Developers report that such a driver then keeps only
  the part of a shared piece past 4 GB, which fits the logs: the card wrote to an address with nothing there (#26), or
  was lost right before a part of its work where that block is copied into video memory (#94). The block is now shared
  in parts within the driver's limit, and its copy in video memory is made of small pages. Checked here (RTX 5070 Ti,
  whose driver gives no limit, so nothing changes there) with the limit set to 4 GB on purpose, and to much smaller
  parts: the picture is right, at the same frame rate. Not tried on a GTX 10 card. Thanks to Water952 (#94) and
  RTFerraz (#26). It needs the game built again by this version.

### Game
- When a file of the game's data fails its check (SHA-256) the first time it is opened, the game now reads it again
  before stopping. A right second read was one bad read, and the game plays on. Otherwise the message says where the
  file came from and what to do: copy the .nup again from your dump, build the game again, or check the drive when every
  read gives other bytes. Until now it stopped with only the file's name. Thanks to a player on RecompLauncher
  (2026-12-03).
- A second cheat, off by default: Infinite health (Game settings, in the launcher and in RecompLauncher; it takes effect
  when the game starts again). The characters of your team, the one you play and your partner, keep all their hearts in
  battle: hits still land and enemies fall as before. Checked here in a story battle among enemies that took hearts
  away with the cheat off: with it on, both characters stayed full for minutes, with either one played, while the
  enemies were defeated as usual. Thanks to GiseleLafontaine for the request (#65). It needs the game built again by
  this version.
- A third cheat, off by default: Infinite battery (Game settings, in the launcher and in RecompLauncher; it takes effect
  when the game starts again). Placing a Zonai device leaves the battery's cells as they are. Checked here in a story
  battle: with the cheat on, four fire devices placed one after the other left the battery full; with it off, two of
  them took it from 900 to 542 (three cells are 900). Thanks to GiseleLafontaine for the request (#65). It needs the
  game built again by this version.

### Controllers
- The tutorials' pictures show the ZL and ZR of the controller you use, or your keys, in place of the Switch's: the
  dark ZL and ZR badges on the item bar and beside the skill list, 50 of them in 25 pictures of every language. Still
  Switch buttons there: L and R in their boxes, and the skill wheel when all four of its letters are faint. Checked by
  drawing them with the game's own code on the pictures for an Xbox and a PlayStation pad and the keyboard; not seen
  in the game yet. Thanks to a player on RecompLauncher, who asked for PlayStation buttons on 2026-11-21.
  It needs the game built again by this version.

### Launcher
- Choosing on the Controls page the device another player already has now gives that player Automatic, as the "Use as
  player" buttons do. The game gives a device both players name to player 1 alone, so player 2 was left without one.

## 0.4.1 (2026-12-04)

### Graphics
- Graphics cards with 6 GB of video memory, and any card whose video memory cannot hold the game's 4.6 GB block of
  graphics data, no longer read that block from system memory at every draw, which held some battles to about 10
  frames per second (#33, #74). Only the parts of it the game is using now go to video memory, about 200 MB in a battle, and
  parts it stopped using make room when it needs more. On this PC, with a 6 GB card's limit simulated on an RTX 5070
  Ti, the training field went from about 20 to about 57 frames per second, as fast as with the whole block in video
  memory, and a check of the data copied to video memory against the game's own found no difference that the whole
  block does not also show. It was not tried on a real 6 or 8 GB card here: please tell me how it goes, with the
  newest `game-*.log`. It needs a graphics card and driver with Vulkan's sparse buffers (when they are missing, the
  log says "no partial mirror" and the block is read as before). If something looks
  wrong, Memory for the game's graphics data set to System memory goes back to the old way. It needs the game built
  again by this version. Thanks to felixchenxxx-sudo, whose analysis in #74 showed the cause, and to
  FredericVincent0 (#33, RTX 2060) and resnato (#66, GTX 1660 SUPER), who reported it.

### Launcher
- The help of Memory for the game's graphics data says what Automatic does on a card with too little video memory.
- Library updates (the launcher's npm packages, `windows-sys` and the Rust crates' minor versions).

## 0.4.0 (2026-12-04)

### Game
- Mods from a folder, for a fan translation or other changed files: put each mod in the game folder's `mods`
  folder as `mods/<mod name>/romfs/…` (with RecompLauncher, the install folder's `game/mods`, which its Open Mods
  Folder button opens), the layout emulators use, and its files are played in place of the game's own, or added. A mod
  copied from an emulator together with its title ID folder works too. Mods load in name order, the first one keeps a file that two of them change, and the
  game's log lists what each one changes. A mod's `exefs` folder (code patches) is not loaded: the game's code is built
  on your PC from your .nup. It needs the game built again by this version. Thanks to tolmaksuper-dev for the
  request (#67).
- A cheat, off by default: Infinite rupees (Game settings, in the launcher and in RecompLauncher). Upgrading weapons,
  buying and the other costs leave your rupees as they are, and the rupees you earn are still added. Right after a
  purchase the forge's counter can still show the price taken, until it reads the rupees again. Checked here at the
  forge: with the cheat on, two weapon upgrades of 400 rupees left the 3164 rupees as they were and selling an alloy
  then made them 3264; with it off, one upgrade took 400. Thanks to GiseleLafontaine for the request (#65). It needs
  the game built again by this version.

### Graphics
- AMD Radeon cards on Windows no longer freeze the game a few minutes into play (code 70, "device lost", the whole
  PC stalling for a moment). The cause was found in the shader translator. The game's lighting shader sends a pixel
  that no light touches to a helper role, and that pixel goes on running. The translator ended that pixel instead.
  AMD's Windows shader compiler then left out a check the game relies on. A few of those pixels came back into the
  light loop, which then never ended. The translator now does what the console's GPU does, so the check stays.
  This was shown with AMD's own shader compiler (from Radeon GPU Analyzer), which compiles the game's lighting shader
  the same way for RX 7000, RX 9000 and Radeon 890M graphics. It was not played on a Radeon here. NVIDIA cards and
  Linux (RADV) draw the same as before. Thank you xdrew760x: your step-by-step search through the light types in
  #55 led straight to it. Thanks also to hellknight0000, copy1857 and maioro (#10), benkra66 (#16),
  spankyjnco (#49), whiterise93 (#50), troglol and jmancometh777 (#54) and the players on RecompLauncher who
  sent logs from their RX 7900, RX 9070 and RX 9060 cards. It needs the game built again by this version, and the
  game's shaders are translated again once after that.
- RTX 5060 Ti and RTX 5060 Laptop cards with NVIDIA's 591 drivers lost the device (code 70) when the first battle
  started, every time, in the same compute shader of the game's particle effects. In one of that shader's loops, the
  test that ends it read a value that nothing had set yet: the shader translator kept the game's registers in
  variables that started undefined, and the loop taken by some effects ended only if the driver happened to read that
  value one way. Every such variable now starts at zero, so the loop ends the same way on every driver. Not run with
  a 591 driver here; on this PC's RTX 5070 Ti (driver 621.47) the title screen and a battle in the training field play
  as before. Players with the same cards on drivers 617 and 621 report on RecompLauncher that the game runs, so
  updating the NVIDIA driver is worth doing too.
  Thanks to LeePoseidon for the six logs and the test that skipped that one shader (#64), and to calamitousage for
  the first report (#45). It needs the game built again by this version.
- Opening the in-game menu no longer stalls the game and can no longer crash it in AMD's driver. With a game
  resolution chosen in the settings (not Automatic), the menu worked out what Automatic would pick, for its Display
  page, by starting a second, short-lived Vulkan instance beside the game's. It now reads the card the game already uses. The
  log of the crash showed a 1.4 s stall and then the crash in `amdvlk64.dll`, both right after the menu opened. Not
  run on a Radeon here. Thanks to ApArtGirlBrock for the log (#71).
- The in-game menu gets ready when the game starts, so it should open more often when the graphics card's memory
  fills up later (not yet tried on a card whose memory is really full).
- If the menu still cannot open, the game keeps running with your controls, and a note says how to try again and what
  frees memory: at the top of the picture when it can be drawn, and in the window's title.
- After a new window size, the menu keeps its letters when memory is too full to make new ones. Found while following
  ApArtGirlBrock's report (#71, thank you); whether this was what closed the game there is not known yet: a log from
  this version will tell.
- With the graphics card's memory full, the picture no longer switches between two colour looks from frame to frame;
  its colours may look slightly off until memory frees up.
- With DLSS or DLAA, turning the camera around a character, or a character moving across the picture, no longer leaves
  dark copies of its outline behind it. A character running in the dark still stays solid, as since 0.3.6. Found
  reproducing Shiko-Tre's report (#35, thank you) in the first mission's cave; a player on RecompLauncher saw the
  trails with DLSS and not with FSR on 2026-11-28 (thank you). Checked in the scene of #35 too, the first scene of a new
  game with the camera circling Zelda: the copies were there before and are gone.
- In a small window on a screen set to a large scale (1280 × 720 at 200 %), the in-game menu's tabs no longer run
  under its version line. Found in this version's review.
- When the graphics card refuses a frame or a new window size (its memory full), the game skips it and tries again
  instead of slowing to a frame every five seconds or closing. Found in this version's review; not seen in a player's
  log. These menu and picture changes were tried on an NVIDIA card only, not yet on AMD or Linux.
- HUD position (Display, in the launcher and on the game menu's Screen page): with a 21:9 or 32:9 game resolution,
  Edges puts the battle HUD's hearts, gauges, character portraits, combo list and button hints at the screen's left
  edge, and its minimap (with its icons, enemy dots and objective), objectives and item and message windows at the
  right, instead of the 16:9 middle. Menus, movies, the world map and the names and markers over units are not
  moved. Middle, the game's way, is the default; a change shows from the next battle, and at 16:9 it changes nothing.
  Checked here in the training field and a story battle at 2560 × 1080, 3440 × 1440 and 5120 × 1440. Thanks to
  JiangYunWeiShu for the request (#44). It needs the game built again by this version.

### Controllers
- With the menus confirming with the bottom button (Xbox, PlayStation and other controllers, or Confirm button in
  menus: Bottom button), two places still showed the console's buttons. The Controls panel in the Options put Choose
  beside the right button and Back beside the bottom one, and the Enter hint beside a place on the map showed the
  right button. Both now show the button that does it. Thanks to The-Gaymer for the report (#18). It needs the game
  built again by this version.
- Battle buttons of their own: Controls has a row for each battle action (dodge, attack, strong attack, special
  move, special actions, block, L and ZR, behind Show advanced options) that moves it to another button in battle
  only, so dodge can be on R while the bottom button still goes back in the menus. The buttons are named where a
  Switch controller has them. The list of hints at the side of the screen, the special actions wheel and the battle
  HUD's button discs show the button you moved an action to. Thanks to The-Gaymer for the request (#20). It needs
  the game built again by this version.
- Camera speed goes up to 300 % in the launcher's Controls and in Age of Decomp's menu in the game: the right stick and
  the mouse turn the camera up to three times as fast. The setting now sets how fast the game turns the camera, at every
  stick position. Below 100 % it is now really that share of the speed: up to 0.3.9 it scaled the stick, and the game
  does not turn the camera until the stick is more than half way, so 60 % turned it far slower than that. Checked here:
  at 200 % one push of the stick turns the camera as far as two pushes at 100 %. Thanks to The-Gaymer for the request
  (#19). It needs the game built again by this version.
- The pictures in the game's tutorials show the buttons of the controller you use, or your keys, as the rest of the
  game does. They are screenshots of the game with its button discs in them: the hints under a menu, the item bar's
  discs, the skill wheel's, the combo list's, the four buttons beside the HUD's skills. 625 buttons in 159 pictures,
  every language's, are drawn again in their own colours when a picture is shown. Still Switch buttons there: ZR, L
  and R in their rounded boxes, and the skill wheel when all four of its letters are faint. Thanks to a player on
  RecompLauncher, who asked for PlayStation buttons on 2026-11-21.
  It needs the game built again by this version.

### Launcher
- When the setup stops early, the saves it found in the game folder go back where they were, and the settings it found
  there are not carried to another game folder. Found in this version's review.
- The setup no longer says the game is ready while saves it set aside are still outside the game folder. If they cannot
  go back (another program has them open), the page turns amber and says where they are, in your language, with a
  button that opens that folder: close that program and press Put the saves back.
- Home's quick settings are one line each: the full advice stays on the Display page.
- The System page no longer shows an empty "Anonymous diagnostics" section when this build has no diagnostics service.

### Linux and Steam Deck
- The AppImage opens the launcher's window on SteamOS and on every Linux without WebKitGTK 4.1: it now brings its own
  WebKitGTK 4.1 and GTK 3, taken from Ubuntu 22.04, and uses only the graphics driver, X11 or Wayland and the fonts of
  the PC. The download is about 60 MB larger. Checked here on a Linux without GTK and WebKitGTK: the window opens and
  the file chooser works; not tried on a Steam Deck here. The window needs glibc 2.35 or newer (Ubuntu 22.04 and newer,
  SteamOS), as the libraries it brings do; on glibc 2.34 (RHEL, Rocky or Alma Linux 9) the AppImage says so instead of
  opening it and points to RecompLauncher, whose setup and start need only 2.34. Thanks to zetto32-hash, who reported
  it (#51), and to pyromancer5, who confirmed it on 0.3.9.

## 0.3.9 (2026-12-02)

The game you built keeps playing. The launcher offers to build it again for this version's engine (RecompLauncher
does it by itself at the first start); the changes to the game itself below need that build. Setup keeps your settings and
saves.

### Game
- A game resolution for 32:9 screens: 5120 × 1440. The game shows more of the world at the sides, not stretched; the
  HUD and the menus keep their shape and stay in the 16:9 middle, and movies have black bars at the sides, as at 21:9.
  The game drew its picture into a 3840 × 2160 image of its own, too narrow for 5120 pixels; that image is now made as
  wide as the screen. Automatic picks 5120 × 1440 on a screen of that size when a dedicated graphics card has 16 GB.
  It needs the game built again by this version. Thanks to ahmadsultan1990 for the request (#8).

### Graphics
- The shader translator no longer counts a storage buffer's address from a multiple of 16 bytes on AMD Radeon cards
  and the Steam Deck, which take each buffer at its exact address; only a shader reaching a buffer through one of
  several possible addresses did so. A check of all 95,655 of the game's shaders found none that takes that path, so
  the game draws the same as before: it keeps a future one right. Found while following a lead from Kirby Air Riders
  Recomp's 0.2.4, which fixed the same kind of mismatch on NVIDIA. The game's shaders are translated again once after
  this update (a few seconds at the first start on the maintainer's PC).

### In-game menu
- Opening the game's menu could end the game in the graphics driver when the menu needed larger buffers for what it
  draws and the card could not give them: the menu then went on with memory it had already given back. Now that frame's
  menu is left out and the game's log says why. The log ApArtGirlBrock sent (#71, RX 6750 XT at 1440p, its video
  memory full) ends at that place: thank you. Not tested on a Radeon here.

### Linux and Steam Deck
- *Memory on demand* set to *On* no longer stops the game at its start with code 70. Linux already gives the game its
  memory as it is first used, so the setting changes nothing there (its description says it is for Windows) and the
  game's log says so. Checked by building the engine on Linux; not played on Linux here.

### Setup
- A wrong file picked in RecompLauncher's setup is now named: the setup says which one (your game's .nup or the DLC
  .nup) and why, so RecompLauncher can send you back to that file with the reason (on the file's row, in versions of
  RecompLauncher after 0.90 Beta 70). A DLC file that is the game's own .nup, is no .nup or holds no DLC of the game
  is now refused by that check, before the build starts.

### Diagnostics
- When the graphics card stops answering (code 70), the game now stops at once with the card's report, instead of
  first finishing work the card never did. The log no longer shows "GPU QUADS indirect conversion not written" lines
  then: they came from the crash, not before it. Found in the logs of benkra66 (#16) and LeePoseidon (#64). The
  crashes themselves are still being worked on.
- GitHub's report forms take the log file in their *Logs* box: drag the `game-*.log` into it. The box turned what was
  written into a code block, and GitHub takes no files there. Thanks to ApArtGirlBrock, who said so (#71).

## 0.3.8 (2026-12-01)

The game you built keeps playing. The launcher offers to build it again for this version's engine (RecompLauncher
does it by itself at the first start); the changes to the game itself below need that build. Setup keeps your settings and
saves.
0.3.7 was not released on its own: its changes are part of this version.

### Game
- 90 and 120 FPS, experimental: *Frame rate* offers them in the launcher, in RecompLauncher and in the game's menu. The
  game's movement, animation, effects, camera and timers follow each frame's real length there, so they keep their
  speed; at 30 and 60 nothing changes. They need a game built by this version, a restart when the game was started at
  30 or 60, and a fast processor: a crowded training field ran at 90 and at 105 to 118 on the maintainer's PC (Core
  Ultra 7 265K, RTX 5070 Ti, 1080p with DLAA). A story mission played on it at 120, 1440p with DLAA and frame
  generation 6x, drew 48 to 108 frames a second most of the time, 61 in the middle. Two players, bosses and a whole
  playthrough are not tested at them yet: please report what moves at the wrong speed, and where. Setup's
  *Experimental frame-rate profile* is gone, because every game is built with it now. Asked for by Duppy316 (#22) and
  by a player on RecompLauncher (2026-11-21): thank you.
- The processor has about 0.5 ms less to do for each frame of a battle (a larger table of the shaders in use).
- The game ends when its window is closed, also after a game with NVIDIA's frame generation: it could stay behind in
  NVIDIA's own code, with its window gone and its graphics memory still in use. Seen once in eight closes here.
- A start that ended now and then in the early load (code 71, seen here once in about a hundred starts) no longer does:
  the game asked for a place in its job queue when the queue was full, and Age of Decomp now waits for one, as it
  already did at the sister calls.
- Linux and Steam Deck: the copies of graphics commands the game has not used for a while are packed, as on Windows,
  where that saves 0.4 to 1.4 GiB of memory. Not run on Linux here: please say in a report how it goes.
- *amiibo settings* in the game's title menu no longer ends the game with code 70. The game asks the console's clock
  whether the day's amiibo may be used, and Age of Decomp did not answer that question. Without an amiibo reader the
  menu comes back to the title. The log supermahars sent (#36) ends at the same place of the game: thank you.
- The game needs less of the processor: the thread that prepares the graphics card's work did about 4 ms less a frame in
  a battle on the maintainer's PC (13.8 to 9.4 ms, Windows). Age of Decomp looked up a diagnostic switch in the system's
  environment at every draw; it now reads it once. It helps most where the processor holds the frame rate.

### Graphics
- NVIDIA DLSS and DLAA and AMD FSR keep the picture's history again while a character glows with a Sync Strike ready.
  The game then draws that character once more into another image, and Age of Decomp lost the scene's camera there: the
  upscaler started over at every such frame, so edges were jagged, and frame generation was told the picture had
  changed completely. In a run of the training field that was more than half of the frames; now it is none.
- DLSS, DLAA and FSR also lost the camera during a special move: its shots bring the camera's near plane closer than
  the rest of the game does, and Age of Decomp did not recognise that camera. Tried with Zelda's special move: none of
  its frames lose the camera now. FSR is also given each shot's own near plane.

### Launcher and in-game menu
- A note under each graphics setting that matters says how to set it best: game resolution, frame rate, screen sync, 3D
  rendering, upscaling and its quality, frame generation (frames drawn times its number should not pass your screen's
  Hz: 6x at 60 drawn is 360, and a 120 Hz screen cannot show them), edge smoothing, HDR, the performance overlay and
  *Draw on a second thread*. In the launcher in English, Italian and Simplified Chinese, in the game's menu in Russian
  too; RecompLauncher shows it after the setting's description, in English.
- The game's menu in Simplified Chinese shows its descriptions, hints, badges and page titles: they were question marks,
  because only the rows' own type had Chinese characters.
- Setup's line under the progress bar is in the launcher's language, like the list of steps below it; it was always in
  English. Its times no longer read "1 min 60 s".
- The first controller press in the launcher could move the focus twice: the window read the controllers by itself
  too until the launcher's own reading had sent a press. It now leaves them to the launcher from the start.
- The Controls page's live test shows only the controller chosen: right after a switch it could show the last one's
  sticks and buttons.
- Choosing where the game goes no longer holds the window while the free space is read, which can take seconds on a
  network drive that does not answer.
- Linux: an empty or relative `XDG_DATA_HOME` is ignored, as the XDG rules say; the launcher kept its data in the
  folder it was started from then.
- The setup's `compiler.log` no longer holds about two hundred warnings about the engine's vector code (211 in a build
  of the engine's runtime on Linux here).
- The update check and the download no longer look for a GitHub login on your PC: they never need one. If GitHub has
  had too many requests from your network, the launcher says to try again in an hour.
- The performance log can be turned off: *Performance log* in the game's menu (Advanced, Diagnostics) and in the
  launcher's and RecompLauncher's settings (Diagnostics). It stays on by default, because it is what a bug report
  needs. Before, the launcher always turned it on, and the menu's row was greyed out. Thanks to sonic-un for the
  report (#43).
- The launcher keeps the 10 newest game logs, launch logs and setup logs and removes the older ones. Before, every Play
  and every setup added one more and none was ever removed. Thanks to sonic-un (#43).
- The setup's `compiler.log` no longer holds 902 copies of one warning about the memory allocator's header, half of its
  size. Seen in the log Shiko-Tre sent (#35).
- Two libraries of the launcher updated for their security fixes: cookie 0.18.3 and url 2.5.9.

### Diagnostics
- The game's log says when 60 scenes in a row had no camera for DLSS, DLAA and FSR, and when it came back, so a case
  like the two above shows in a report's log.
- The game's log is about a third smaller with the performance log on: the memory and texture lines that were written
  every 60 frames are now written every 600, as the video memory lines already were. Measured on the log of #16, where
  those lines were 40 % of it (#43).

## 0.3.6 (2026-11-28)

Build the game again once after installing this version (RecompLauncher does it by itself at the first start). Setup
keeps your settings and saves.

### Steam Deck
- On a Steam Deck, or with *Device profile* set to *Steam Deck*, the game stopped at every start with code 70 unless a
  game resolution had been chosen: the profile asked for 1280 × 800, which is not one of Age of Decomp's game
  resolutions. It now gives 720p, which the Deck's screen shows with black bars above and below, as *Automatic* does
  there. It also no longer asks for 40 FPS, which plays at 60 anyway and stopped the game with the experimental
  frame-rate profile. Found in a code audit; not run on a Steam Deck here.

### Launcher
- Every update installed from *System → Updates* left the whole previous version beside the launcher, about 800 MB
  each time, in a hidden `.aod-update-…` folder. The next update now removes the folders of updates that went in,
  so only the version before the one you play is kept.

### In-game menu
- In Simplified Chinese, the frame rate's description spoke of 90 and 120 FPS, which the menu does not offer. It now
  says what the English one says: 60 FPS is the game's normal speed, 30 FPS saves power.

### Graphics
- With DLSS or DLAA, turning the camera around your character no longer leaves see-through copies of it and of the
  units around it. Thanks to Shiko-Tre for the report, the logs and the tests (#35).
- The game no longer stops with code 70 after a long session when a texture it had to drop for video memory was drawn
  again. Thanks to a player on RecompLauncher for the crash log (2026-11-27).
- DLSS and DLAA now keep the image they rendered when NVIDIA Streamline warns that the video memory budget was exceeded.
  Before, the first warning turned DLSS off for the rest of the session. Thanks to satoshi-banjiu for the fix and for
  testing it on an RTX 4060 Laptop GPU (#37).
- At 3840x2160 the Gallery's Music list showed every title mixed with the others. The game draws those titles through
  one texture of its own, and at that size they no longer fit in it. They are now laid out there at the menus' own
  size and scaled with the rest of the screen. Thanks to The-Gaymer for the report and the screenshots (#23).
- Game resolutions for 21:9 screens: 2560 × 1080, 3440 × 1440 and 3840 × 1600. Battles show more of the world at the
  sides, not stretched; the HUD and the menus keep their shape and stay in the 16:9 middle, and movies have black bars
  at the sides. Automatic picks them on a 21:9 screen of that size when a dedicated graphics card has the memory: 12 GB
  for 2560 × 1080, 16 GB for the other two. The window size list has 2560 × 1080 and 3440 × 1440 too. 32:9 screens are
  not supported yet. Thanks to ahmadsultan1990 for the request (#8).
- Field of view: a new setting (Display in the launcher, Picture in the game's menu) from 70 % to 140 % of the game's
  own view in battle. The names and markers over the units stay on them, and the character model in the Plus menu keeps
  its size. Thanks to The-Gaymer for the request (#21).

### Diagnostics
- With *Draw call markers* on, the log of a graphics card that stops answering (code 70) also names the game's compute
  passes, not only its draws, so a crash in one of them is no longer put on the draw before it. When the card stopped
  right after a draw, the log no longer says that draw had finished: it says the crash is in that draw or in what came
  right after it. For the Radeon crashes reported by hellknight0000 (#10) and benkra66 (#16), and copy1857's runs
  on a Radeon 8060S (#10).

## 0.3.5 (2026-11-26)

Build the game again once after installing this version (RecompLauncher does it by itself at the first start). Setup
keeps your settings and saves.

### Controllers
- With DS4Windows, DSX, Steam Input or another tool that turns a controller into keys or mouse motion, the menus kept
  going back to confirming with the right button and the button pictures to the keyboard's: the keys the tool sent
  together with the pad's own buttons made the game think the keyboard was in use. Keys or mouse motion that come
  within a quarter of a second of the pad's own input now leave the pad the device in use. Thanks to The-Gaymer for
  the report and the logs (#18).
- Rumble and motion controls reach Joy-Cons and a handheld-mode controller too: the game asked for them with the
  handle of another controller style and got nothing. Thanks to bdzdq for the report
  (Alano6678/hwaoi-recomp#33).
- A burst of input while the game's own menu is busy no longer loses a button's release, which could leave a button
  held in the menu.
- New setting *Camera speed* (Controls, in the launcher and in the game's menu): lower it to turn the camera more
  slowly with the right stick and the mouse, down to 60 % of the game's own speed. A camera faster than the game's
  needs a change in the game itself and is still to come. Thanks to The-Gaymer for asking (#19).

### Launcher
- The launcher speaks Simplified Chinese too: *System → Language → 简体中文*, or *Automatic* on a Chinese desktop
  (outside Taiwan, Hong Kong and Macau, as the game's own menu decides). The text is drawn with the system's Chinese
  font. The game's own settings menu (Esc) already had Simplified Chinese. Thanks to zerocreator0 for asking (#25).
- Setup makes the temporary folder the compiler writes into when the one the system names does not exist, instead of
  failing with "unable to make temporary file" (RecompLauncher's setup step can name a folder it never made:
  elripalda/RecompLauncher#551).
- Settings changed quickly one after the other are saved in the order you made them, and a change the launcher could
  not save no longer shows "Saved" on the Controllers page.
- Two settings saved at the same moment no longer overwrite each other's file, which could lose one of them.

### Diagnostics
- With *Draw call markers* on, the log of a graphics card that stops answering (code 70) also says what came between
  the last draws (a barrier inside the pass, a pass that ended and began again, a QUADS conversion) and which of its
  own targets a draw reads, so one log tells more about a crash. For the Radeon crash in a fight reported by
  benkra66 (#16).
- New diagnostics setting *Draws that read their own picture*: *Restart pass* is a test for Radeon cards whose
  driver stops answering (code 70). If it keeps your game running, please tell us in a report (#16, #10).

## 0.3.0 (2026-11-24)

Build the game again once after installing this version (RecompLauncher does it by itself at the first start). Setup
keeps your settings and saves. Windows and Linux have the same version and the same game.

### Linux and Steam Deck
- Age of Decomp now runs natively on Linux: `AgeOfDecomp-v0.3.0-Linux-x64.AppImage`, and a `.tar.xz` of the same
  folder. Like the Windows version it builds the game on your PC from your own .nup, with nothing to install: the
  compiler and every library the game needs are inside. It runs on SteamOS 3 and on any distribution with glibc 2.34
  or newer (Ubuntu 22.04, Debian 12, Fedora 36 or newer), with a Vulkan 1.3 driver.
- On a Steam Deck or another handheld with SteamOS or Bazzite, set it up and play through RecompLauncher: its setup and
  Play need no window from us. The launcher's own window needs WebKitGTK 4.1 from your system and says so when it is
  missing.
- Looking for your .nup, the launcher also searches the drives Linux mounts in /run/media and /media, such as a Steam
  Deck's SD card.
- The Linux build follows the model of DKB Recomp's self-contained Linux release (Lucas-blip-png): LLVM's own
  compiler and Valve's Steam Runtime 3 SDK, so the game it builds runs on SteamOS and on every distribution since.
  Thanks to everyone who asked for an AppImage in Alano6678/hwaoi-recomp#14, among them omegaxis64-pixel and
  alucardxs.

### Controllers
- In the launcher, the controller's left and right now move sliders (volumes, render scale and the others): they
  only moved with the keyboard's arrow keys.
- In the game's Controls menu, giving an action the key it already has in that place no longer drops its other key.

### Display
- On Linux, a window size you choose comes out at that size on a desktop scaled above 100 %: at 150 % a 1920x1080
  window came out 1280x720.

### Stability
- The game no longer ends with code 70, "RomFS cache missing or truncated", when its folder was moved or renamed after
  the build: Play now tells it where its resource cache is.
- When the launcher cannot read its own settings as it starts, it says so with a Try again button instead of loading
  for ever.
- A Play pressed right after the game closes no longer leaves the controllers with the launcher, and a Cancel pressed
  as Setup starts is no longer forgotten.
- Two game starts in the same second no longer write into the same log, and on Linux a game that a crash or the system
  ended shows its code instead of none.
- Setup removes only empty folders when it puts saves back after a build, and a save copied from an earlier game
  folder comes with its account or not at all.

## 0.2.1 (2026-11-24)

Build the game again once after installing this version (RecompLauncher does it by itself at the first start). Setup
keeps your settings and saves.

### Picture
- A Sync Strike's close-up of the two characters' hands shows them lit by the strike's warm light, as on the console,
  no longer dark grey or black. The close-up drew at the console's 1600x900 while the rest of the game draws at your
  resolution, so the game measured its exposure and toned only its top-left corner; it now draws at your resolution
  too. Every pair's Sync Strike had it.

### Controllers
- On Xbox, PlayStation and other controllers the game's menus confirm with the bottom button (A, cross) and go back
  with the right one (B, circle), and their button guide shows them so. Battle keeps every button where a Switch
  controller has it, so the bottom button still dodges. A Switch controller and the keyboard keep the game's way.
  Change it in Controls: Confirm button in menus.
- A mouse cursor on the map, which 0.2.0 listed as being worked on, is not coming: the game never turns on the mouse
  support its engine has, it does not read a Joy-Con 2 used as a mouse, and its map cursor moves with the left stick.
  With the keyboard and mouse, the mouse still turns the camera and its buttons are game buttons you can change in
  Controls.

### Performance
- On a PC with 16 GB of RAM the game no longer drops to 5-10 frames per second in battle when little of Windows'
  memory is free as it starts. The game copies its 4.6 GB block of graphics data into the graphics card's own memory
  only when Windows has room for it (on Windows that copy counts against the same memory limit as RAM); it now also
  counts the room Windows can still give by enlarging a page file it manages itself. Without the copy the card reads
  that data over PCIe on every draw. New: Performance → Memory for the game's graphics data, among the advanced
  settings: Video memory keeps the copy whatever Windows has free, System memory never makes it. Thanks to
  seeep1337 (#15), who sent the log and found that Video memory brings the game back to 30 fps and more.

### Stability
- A battle no longer ends with code 70 ("GPU QUADS indirect validation failed") when the graphics card leaves one
  of the game's quad draws unconverted: that draw is skipped and the log says so. Thanks to benkra66 (#16), whose
  Radeon RX 9070 XT stopped there while fighting Beta Elite Constructs.

## 0.2.0 (2026-11-23)

Build the game again once after installing this version. Setup keeps your settings and saves.

Playing on an AMD Radeon card? Turn on Diagnostics → Draw call markers before you play: it is among the advanced
settings, in the launcher and in RecompLauncher. If the game stops with code 70, send the report with its log: with
the markers on, the log says what the card was drawing when it stopped, which is what is needed to fix it on cards
we do not have.

### RecompLauncher
- Made for RecompLauncher 0.90 beta 68: RecompLauncher checks the .nup you pick and refuses one without update 1.0.3
  right away, and it runs the setup again by itself after every Age of Decomp update: when the game needs no new
  build, that takes about ten seconds. Update RecompLauncher when it offers beta 68.
- RecompLauncher's setup runs AgeOfDecomp.exe itself, the program you start, as RecompLauncher's guide asks: one
  program for the setup and the game. aod-cli.exe is still there for a console.
- Setup no longer stops with code 4, "Output folder is not empty", when the game's folder holds saves before its first
  build, as RecompLauncher's cloud saves or a restored backup can put them there. Setup puts saves and logs aside for
  the build and back when it is over; a file it does not know stops it with that file's name. An update in place was
  never affected: the built game stays in its folder and is built again there.

### Picture
- Above 1080p the game's menus, map and movies fill the picture instead of sitting small in the middle. Thanks to a
  player on RecompLauncher who reported it on 2026-11-19, and to ripps818, whose work it is
  (Alano6678/hwaoi-recomp#22).
- Fullscreen shows the whole picture from the start. Before, the game could open in fullscreen with the picture only
  in the top left corner, or with thin black bands, until F11 was pressed twice. Thanks to kenroark on RecompLauncher,
  who reported it on 2026-11-21.
- New: Game resolution → Automatic, the default. The game takes your screen's resolution when your graphics card has
  the memory for it: 1440p on a dedicated card with 12 GB of video memory, 4K on one with 16 GB, 720p on a screen
  smaller than 1080p, and 1080p otherwise. Game resolution's description now says how much video memory each size
  wants: a size your card has too little memory for may stop the game while it loads (at 4K the game's texture pool
  alone takes about 7 GB). Thanks to the player on RecompLauncher who tried 1440p and 4K on a 12 GB card and wrote
  what happened (2026-11-22).
- New: Upscaling (Display) with NVIDIA DLSS next to AMD FSR. Upscaling quality goes from DLAA, which only cleans the
  edges at full resolution, to Quality, Balanced and Performance, which draw the 3D scene smaller and scale it up for
  more speed. DLSS needs an RTX card and NVIDIA's own DLSS file, as DLAA did in 0.1.2; a saved DLAA setting becomes
  DLSS with DLAA quality. Asked for upstream by lustrousdragon (Alano6678/hwaoi-recomp#29).
- New: Frame generation (Display) on GeForce RTX 40 and 50 cards. NVIDIA DLSS draws extra frames between the game's
  own, from 2x up to 6x: on an RTX 5070 Ti at 1440p the game's 60 frames per second reach the screen as 237 at 4x and
  359 at 6x. A factor your card cannot do is brought down to the highest it can. The game itself still runs at 60,
  and your input is felt a little later. It works with or without Upscaling, adds frames only while the game's
  window is in front, rests in the menu, in movies and on loading screens, and shows its frames without waiting for
  the screen (Screen sync is Off while it is on). It needs NVIDIA's own frame generation file: the launcher downloads
  it from NVIDIA when you turn the setting on, and in RecompLauncher the setup does when you tick NVIDIA frame
  generation. The frame rate overlay shows the frames shown and the ones drawn. A player on RecompLauncher asked for
  more than 60 frames per second on 2026-11-21: this is how far it goes while the game's own speed is tied to 60.
  Thank you.
- New from upstream, thanks to ripps818: AMD FSR 3.1 and FSR 4 upscaling (Alano6678/hwaoi-recomp#25), SMAA edge
  smoothing (#23) and HDR10 output (#24).
- New: HDR output is in the launcher and in RecompLauncher too (Picture), with its three brightness values. It was
  only in the game's own menu. It gives an HDR screen an HDR picture, so the desktop's HDR does not dim or wash out
  the game; HDR has to be on for the screen in Windows.
- NVIDIA DLSS, DLAA and frame generation no longer turn a running character see-through in dark places. The game
  tells DLSS only how the camera moves, not each character: a character the camera follows stays in place on the
  screen, while DLSS mixed the ground behind it into it, and in the dark, where the two look alike, the character
  faded away. The game marks its characters in the picture, and now each of them gets its own movement, and where the
  picture of the frame before belongs to something else (the ground a character has just left, a rock that now hides
  it) DLSS starts again from the new frame there. A faint trail can still show, only in the very few scenes where
  Zelda holds a torch before a fight. Thanks to the player on RecompLauncher who reported the blur behind Zelda on
  2026-11-21 and checked that it goes with DLAA off.
- Fullscreen's description says what it is: a borderless window that fills the screen, as it has been since 0.1.2.
  Thanks to the same player, who asked for borderless fullscreen.
- HDR output and its brightness values are greyed out in the launcher while no screen of the PC has HDR turned on:
  the game would draw its usual picture then. Turn HDR on for the screen in Windows and come back to the launcher.
  RecompLauncher's own settings tab cannot know about the screen and keeps them as they are.
- Screen sync is greyed out while Frame generation is on, because frame generation shows its frames without it. Fit to
  the window and its Sharpness are advanced options now: they only act when the window is larger than the game
  resolution, and the name of the first choice, AMD FSR 1, read as if FSR were on next to DLSS.
- New: an OLED colour profile (Picture): deeper blacks, a little more contrast and saturation.
- The game's window has its own icon, the launcher's seal in other colours, in the title bar, the taskbar and Alt+Tab.

### Controllers
- New: the launcher's Controls page shows every device the game can be played with: the keyboard and mouse, and each
  connected controller with its battery, what it has (rumble, trigger rumble, motion sensors, back buttons) and which
  player it is. For the device you select it shows where each of the game's buttons is, with the names printed on that
  controller (LB and RT on Xbox, L1 and Options on PlayStation, ZL and + on Nintendo) or the keys, only the options
  that controller can use, and a live test with a rumble test.
- The launcher's button hints follow the device you used last: the controller you pressed, or the keyboard and mouse
  after a key or a click. Before, they always showed the first controller's buttons.
- The game menu's Controls page lists the connected devices the same way, shows only the options the connected
  controllers have, and its hints follow the device in use too.
- A controller chosen for a player in the launcher is the one the game uses. The launcher counted controllers of the
  same model from 1 and the game from 0, so with two of them the choice could land on the other one or on none.
- Changed from 0.1.2: every button is where a Switch controller has it, on every controller. On an Xbox or
  PlayStation controller the game's A was the bottom button and its X the left one. Now A is the right button (B on
  Xbox, circle on PlayStation), B the bottom one, X the top one and Y the left one: the normal attack is the left
  button and the strong one the top button, as on the console, and you confirm with the right button. The game shows
  its buttons by position in the combo list, in the skill wheel and in the dots of its hints, so with the old layout
  the button it drew was not the one to press. The Button layout setting is gone, so the drawn button is always the
  one to press: to confirm with the bottom button, move A and B in the game menu's Controls page. A layout saved by
  an earlier version is ignored.
- New: the buttons the game shows are the ones you press. The pictures in the game's hints, tutorials and HUD, the
  skill wheel included, follow the controller you are using: the letters an Xbox controller prints where it has them
  (B to confirm, X for the normal attack) with LB and RT, cross, circle, square and triangle with L1 and R2 on a
  PlayStation controller, and the keys and the mouse when you play with the keyboard. A button you move in the game
  menu's Controls page shows where it is now, at once. Buttons shown in the game (Controls) can also show one maker's
  buttons whatever the controller says it is, or keep the game's own Switch pictures. Where the game draws a whole
  controller, it stays a Switch controller. The small wheels of three buttons, like the one next to Preparativi in the
  camp, follow too: every texture of the game's interface was searched for the four letters to find them. Thanks to a
  player on RecompLauncher, who asked for PlayStation buttons and reported on 2026-11-21 that a button moved to Square
  kept its old picture.
- Buttons shown in the game is in the game menu's Controls page as well, so it can be changed while you play. The
  Button layout row there no longer says that a button you move keeps its old letter.
- The launcher confirms with the big A button of a GameCube controller.
- Changed from 0.1.2: new keyboard and mouse keys, made for a PC. The left mouse button is the normal attack and the
  right one the strong attack, Space dodges, Left Shift (or Z) guards and the middle mouse button is the right stick's
  click (C too). E is still the special move, R the special actions, F the ZR button, Q the L button, 1 to 4 change
  the character and Tab opens the game's menu. Keys you moved yourself stay where you put them.
- With the keyboard, the character wheel shows the keys that change the character (1 to 4) where it showed the
  controller's arrows.
- Changing Rumble strength or Rumble curve makes the connected controllers rumble at once with the new values, in
  the launcher and in the game menu (Trigger rumble too in the game menu), so you feel what you chose.
- Motion controls stays in the game menu's Controls page, greyed with the reason, when no connected controller has a
  gyro the game can read: Switch, Switch 2 and PlayStation controllers have one; Xbox controllers, and controllers
  that work as one, send none, even with a gyro inside. The launcher's Controls page shows Motion controls only for a
  controller that has one.

### Launcher
- The setup builds the game faster, in the launcher and in RecompLauncher: on a 20-thread processor the compiling
  went from about 5 minutes to under 3. It now uses all of your processor's threads but one in eight (it stopped at
  eight before), at a lower priority than your other programs, so Windows or Linux stays as quick as before while it
  works: a test program ran just as fast during a build as without one. The game's one very large function, which
  did not run at all in a test of play, is compiled with a few of the slowest optimisation steps left out.
- New: the Play page says when the game should be built again and why: after an engine update that needs it, when a
  rebuild is only on offer because the engine changed, when the build was stopped, or when your game file is no longer
  where it was. Each comes with its button.
- Display, Picture and Performance settings are named and explained in plainer words, and each Performance setting
  says what it really does.
- F5 starts the game from the keyboard, as the hint bar says.
- A settings file that names Chinese as zh-CN or zh-TW, as the game also accepts, shows in the launcher as 简体中文 or
  繁體中文 instead of an unknown value.
- Game resolution says that Automatic wants a dedicated graphics card, and Italian says Automatico wherever a
  description names that choice.
- The game's update is called 1.0.3 everywhere, the name the console shows. It was called 3.0.0, after the number
  the dump carries inside (196608). It is the same update.
- Setup's check of a .nup that holds the game as its 1.0.3 update alone, with no separate base game inside, says so
  under "Base game". It read "base game missing" next to a green tick. Such a file builds and plays like one with
  both parts.
- A setting that could not be saved no longer stays on screen as if it had been: the page shows the value the game
  will read, and Restore defaults says when it did not work.
- Setup looks for your .nup once when you open the step (with none on the PC it searched again and again), its
  Vulkan 1.3 check asks the graphics card itself instead of trusting that Vulkan is installed, and Cancel pressed in
  the first instant of a build stops it.
- A line you wrote by hand into the game's settings file before the first build is kept by the build.
- A DLSS or frame generation file you pick is checked as the copy the launcher keeps, not as the file it came from.
- Anonymous diagnostics, for players who turned them on, name a lost graphics card and a stop for lack of memory as
  what they are. Both were counted as an unexpected exit.

### In-game menu
- Italian, Russian and Simplified Chinese have every text of the menu. Simplified Chinese is new, from upstream
  (Alano6678/hwaoi-recomp).
- The descriptions of the buttons say what this game does with them where that was checked, and nothing where it was
  not. They used to describe another game.
- Screen sync and the player rows use the same words as the launcher.
- HDR interface brightness says what it sets: the white of this menu and of the performance overlay. The game's own
  HUD belongs to the picture. HDR output names Windows next to Linux for what it needs.
- HDR output and its three brightness rows are greyed when the game's screen shows no HDR (HDR off in the system's
  display settings, or a screen without it), with what to turn on; the brightness rows also while HDR output is off.
  The launcher greys them the same way.
- Window size is greyed in fullscreen and says the size in use, the screen's: it is the size of the window, which
  fullscreen does not use.

### Game
- New: Bonuses for other games' saves (Settings → Game). It tells the game you have Age of Calamity and Tears of the
  Kingdom save data, so it gives the bonus items it has for them as the story goes on. On unless you turn it off.
  Thanks to Konia1234-Pega for asking (#1).
- A game folder that has no save yet takes the save of the folder this PC used before: the standalone launcher's game
  folder when you move to RecompLauncher, or the folder you built into until now. It is copied the first time you
  press Play there, and nothing is deleted or overwritten. The copy goes into place only when all of it is there: one
  that is cut short (a full disk) leaves the folder as it was and is tried again at the next start. Before, a new game
  folder started the game from its beginning while your save stayed behind in the old one. Thanks to a player on
  RecompLauncher whose report of a lost save on 2026-11-21 led to it.
- A save folder you copy into the game folder yourself is found too. When the folder has one save and the game's own
  account has none, the game uses that save: also when you copied `save` without `account.uid`, or started the game
  there once before copying. The log says so in one line.

### Stability
- The game no longer stops with code 70 at the start of the main mission Purging the Shadows, about 70% into the story
  ("required NVN2 stage 1 of program 1538 could not be lowered"). Its effect uses four kinds of graphics instructions
  the engine could not translate yet. All 101,235 shaders of the game went through the engine's translation to find
  every other one like it: 26 more translate now, the ones of that mission among them. Thanks to seeep1337 (#13), who
  found the instruction in the shader, and to DracoBogard, who reported the same stop upstream
  (Alano6678/hwaoi-recomp#27).
- With NVIDIA DLSS on, the game's log no longer fills with one Streamline error four times a frame ("Cannot have
  undefined format": 220,000 lines and 37 MB in half an hour of play). A Streamline message that repeats is written
  five times, then once at every power of ten with its count.
- AMD Radeon, code 70: on Radeon cards with AMD's own driver the game no longer hands its drawing commands to the
  graphics driver from a thread of their own. With that thread the card could stop answering ("device lost") and the
  game ended with code 70, at start or minutes into play; DKB Recomp, which this engine comes from, saw the same and
  ended it this way. A fault in how that thread passed its work on is closed too: it was found and measured by
  tibor-stick in MKW Recomp (adriadam10/mkw-recomp#281). This is not tried on a Radeon here and may not end every
  loss: one tester's RX 9070 XT stopped at the same place with the thread off. Performance → Graphics driver calls on
  their own thread turns it back on for more speed in crowded scenes, or off on any other card. Thanks to
  hellknight0000 and maioro (#10) and to the players on RecompLauncher who sent their reports and logs between
  2026-11-19 and 2026-11-22.
- New: Diagnostics → Draw call markers, for a graphics card that stops answering. With it on, the log names the draw
  calls the card was working on, with their shaders: what is needed to find the cause on a card we do not have. Off
  until you turn it on; it costs a little speed.
- The first time an effect drawn like a camera view appears, such as the cut-in of a Sync Strike, the game waits for
  its new shaders at most a quarter of a second a frame, instead of stopping for seconds: the effect's remaining parts
  are drawn as soon as they are ready, a few frames later. Effects drawn once and kept (lighting tables, shadows) still
  wait until they are complete. Not yet tried with a Sync Strike here: the log says when it happens.
- Setup now prepares, before it ends, every shader your game has already met: it translates them for your graphics
  card and has its driver compile them. The first start after an update, a new build or a moved game folder then
  does not do that work while you play. A new copy of the game has met none yet: the game prepares each shader the
  first time it needs it, as before, and remembers it for the next setup.
- When the game stops showing new frames for 20 seconds, its log says where every thread is. The game is left as it
  is; the report is for the next bug report of a freeze.

### Overlay
- The frame rate counter (F10) sits just under the game's small "NORMAL" label in the top right corner instead of
  covering it.

### Downloads
- `SHA256SUMS.txt` has Unix line ends, so `sha256sum -c` on Linux checks the download.
- The engine folder carries the licence texts of libvpx, Vulkan Memory Allocator and Ninja, which were missing.

### For builders
- The engine is developed in this repository from now on, in `engine/source`. It was imported from HWAoI Recomp at
  `c6c96e6` with everything Age of Decomp had changed; `engine/ORIGIN.md` names its authors. Building from source no
  longer needs `engine.py fetch`.
- `tools/release.py` refuses an engine bundle staged from uncommitted files or older than the repository's engine,
  `tools/engine.py` stops when a licence text of the bundle is missing, and the RecompLauncher check asks for level 3.
- Libraries: ruzstd 0.9 and sha2 0.11 in the NUP reader, zip 9, sysinfo 0.40 and libloading 0.9 in the launcher,
  and the workflows' actions at their current releases (Dependabot's proposals).
- `tools/smoke_game.py` moves the sticks too (`--stick`), for a scripted check that walks.

### Still being worked on
Thank you for these reports too:
- Ultrawide screens (21:9 and 32:9). The game draws everything for a 16:9 screen, so the camera and each part of the
  picture have to be changed one by one: ahmadsultan1990 (#8) and a player on RecompLauncher (2026-11-21).
- Code 70 on AMD Radeon cards where this version's change is not enough, like the place in the first battle where an
  RX 9070 XT stops: hellknight0000 and maioro (#10) and players on RecompLauncher. A report made with Diagnostics →
  Draw call markers turned on is what helps most.
- Code 70 when pressing Play on a Ryzen Z1 Extreme handheld: Ostarion77 (#12) and a player on RecompLauncher
  (2026-11-19). This version's change for AMD's own driver applies to its Radeon graphics too; the log of a start with
  this version says whether that was the cause.
- The enemies' dots missing from the zoomed minimap above 1080p, while the whole-map view shows them. This version
  scales two more of the game's 2D shapes (rectangles and lines) with the picture, which is what the dots looked
  like they were missing; it is not yet seen in a battle.
- Pictures of the game's tutorials that are screenshots with Switch buttons in them keep those buttons.
- Characters' hands and arms are too dark in the close-up of a Sync Strike, where the console shows them lit by the
  strike's light.
- Confirming with the bottom button in the game's menus (A on Xbox, cross on PlayStation) while battle keeps the
  Switch positions. The game has no such setting and reads the same buttons in both, so the place where its menus read
  them has to be found first. Until then, A and B can be swapped everywhere in the game menu's Controls page.
- The game's own mouse support (the Joy-Con 2 used as a mouse, a USB mouse), which could move the cursor on the map:
  the game asks for a mouse, and for now Age of Decomp answers that none is connected.
- Some of the game's shaders still do not translate (running all of them through the engine listed them): none is
  known to be met in play. If one is, the game stops with code 70 and its log names the shader.
- 4K on graphics cards with less than 16 GB of video memory (under Picture).

## 0.1.2 (2026-11-20)

Build the game again once after installing this version. Setup keeps your settings and saves.

### RecompLauncher
- Setup works from start to finish: choose your .nup, press Set Up, and Play when the build is done. Before, the setup
  window refused the copy with "That copy didn't work". Thanks to a player on RecompLauncher who reported it on
  2026-11-19.
- The game comes to the front when you press Play, so your controller works right away. Before, the game opened
  behind the launcher and ignored the controller until you clicked its window. Thanks to a player on RecompLauncher
  who reported it on 2026-11-20, and to kenroark on RecompLauncher, who had to assign the controller again once the
  game had loaded.
- Big Picture starts the game in fullscreen straight away.
- Play checks your .nup and tells the game where it is, so the game keeps reading the right file. A missing or
  different file stops Play with a clear message (code 65).
- A Play that fails leaves a log that RecompLauncher sends with your report, and codes 70 and 71 come with a short
  explanation. Thanks to the players on RecompLauncher whose reports of 2026-11-19 arrived without a log.
- With RecompLauncher 0.90 beta 66 or newer, everything Age of Decomp writes stays in the game's folder, so it moves,
  backs up and uninstalls with the game. The game's page also lists what your PC needs: Windows 10 or newer and a
  graphics card with Vulkan 1.3.

### Picture
- New: NVIDIA DLAA (Display → Anti-aliasing) smooths jagged, shimmering edges at Native 3D resolution on RTX cards. It
  needs NVIDIA's own DLSS file, which Age of Decomp cannot include: the launcher downloads it from NVIDIA once you
  accept NVIDIA's licence, or uses a copy you choose, and RecompLauncher offers it during setup. DLAA is not used in
  split screen. The setting matches the one in ripps818's FSR work upstream (Alano6678/hwaoi-recomp#25).
- 3D resolution → Console (1080p) now draws the picture the game's own way: a 1600×900 scene that the game's upscaler
  brings to 1080p.
- A colour profile chosen in the launcher or in RecompLauncher now changes the picture.
- Frame rate offers 30 and 60 FPS. 90 and 120 sped up the whole game, so a saved 90 or 120 now plays at 60.
- The Field of view setting is gone: this game version has no field of view patch, so it did nothing.
- Split screen copes with more depth and stencil copies. Thanks to Waloumi and everyone who reported the split-screen
  crash upstream (Alano6678/hwaoi-recomp#19).

### Sound
- Master volume now changes the game's sound, up to 300%. Thanks to Scaw14001, who asked for higher volume upstream
  (Alano6678/hwaoi-recomp#17).
- New: Mute in the background, and Audio buffer for sound that crackles or drops out.
- The game plays without sound when Windows has no audio output, instead of closing.

### Controllers
- The launcher hands a Switch 2 Pro Controller's Bluetooth connection over to the game.
- Xbox, DualShock 4 and DualSense button images in the launcher and the in-game menu.

### In-game menu
- A Restart button for the settings that apply at start: the game closes and opens again by itself.

### Stability
- Intel graphics on Windows: the first start no longer closes two seconds in, while it prepares the shaders.
- A crash inside a graphics driver or another library now ends with code 71 and a log line that names it, instead of
  closing without a word.

### Launcher
- Leaving the Display page while NVIDIA's DLSS file downloads no longer hides the download: the progress, then the
  result, are there when you come back.
- The first D-pad press is no longer lost on a page whose first control is disabled.
- Setup builds the game again after you move your .nup to another folder or drive. Before, it stopped with "This
  output belongs to a different source NUP". It still has to be the same copy.
- The launcher asks once whether to share anonymous diagnostics: counts of crash and build-failure kinds and frame
  rates rounded to 5, with no logs and nothing personal. It stays off until you say yes, and System → Anonymous
  diagnostics changes it.

### Still being worked on
Thank you for these reports too:
- Code 70 on AMD Radeon RX 9070 and RX 9070 XT cards, likely the AMD problem followed upstream
  (Alano6678/hwaoi-recomp#21): hellknight0000 (#10) and players on RecompLauncher (2026-11-19 and 2026-11-20).
- A game that does not start on a Ryzen Z1 Extreme handheld: a player on RecompLauncher (2026-11-19). This version's
  log will help find out why.
- Player 2 in split screen, who never joins, and then code 70: kenroark on RecompLauncher.
- Menus and map that shrink to the middle of the screen above 1080p: a player on RecompLauncher (2026-11-19).
- Ultrawide screens (21:9 and 32:9): ahmadsultan1990 (#8).
- The bonuses for Age of Calamity and Tears of the Kingdom save data: Konia1234-Pega (#1).
- A short freeze in the first Sync skill scene: a player on RecompLauncher (2026-11-20), who also wrote that the game
  runs smoothly on an RTX 3080 Ti, as another player did for an RTX 5070.

## 0.1.1 (2026-11-19)
- The in-game menu, the game window and the system report show Age of Decomp's own name, and the game shows the same
  version as the launcher.
- Discrete AMD Radeon RDNA 3 cards (RX 7000) get the Vulkan recorder thread off by default, from PrimeWalkerVN's pull
  request upstream (Alano6678/hwaoi-recomp#20). Thank you!
- Updates in System → Updates download without a GitHub account.
- RecompLauncher: Easy Setup, direct Play and 44 settings.
- Play from the command line works when the output folder is a relative path.

## 0.1.0 (2026-11-18)
- First Windows preview: build the game from your own .nup with a guided setup, a redesigned in-game settings menu in
  English and Italian, updates in System, and a RecompLauncher profile with 44 settings.
