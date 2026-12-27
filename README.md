<h1 align="center">Skies of Arcadia Legends: asset viewer and save editor</h1>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue"></a>
</p>

A viewer and save editor for the GameCube game **Skies of Arcadia Legends**. It runs on your computer, in your browser, and works with the American, Japanese and European versions. Editing Japanese and European saves has had less testing ([Status](#status)).

The viewer shows what is on the disc: enemies, characters, models with their animations, maps in 3D, items and tables, and dialogue. It also plays the music and every sound effect. An enemy's page plays its sounds, and a sound's page lists who uses it.

The save editor changes characters, items, the ship, chests and collectibles. You can also tick any of 317 story steps, and it lists the earlier steps that are still missing. Each step is a flag: a yes-or-no value in the save, such as "Alfonso confronted on the battleship". Ticking a step only sets its flag: it does not move you, and it does not change your party or items. A save can end up in a state the game never expects.

It can also compare two saves and show the event scripts.

<table>
  <tr>
    <td><a href="docs/screenshots/full/enemy.png"><img alt="An enemy with its 3D model and animations" src="docs/screenshots/enemy.png"></a></td>
    <td><a href="docs/screenshots/full/map.png"><img alt="A map in 3D" src="docs/screenshots/map.png"></a></td>
  </tr>
  <tr>
    <td><a href="docs/screenshots/full/sound.png"><img alt="The list of sounds, and who uses the chosen one" src="docs/screenshots/sound.png"></a></td>
    <td><a href="docs/screenshots/full/story.png"><img alt="The story steps in the save editor" src="docs/screenshots/story.png"></a></td>
  </tr>
</table>

> [!IMPORTANT]
> You need your own copy of the game: its program, models, textures, sounds and dialogue are not in this repository. Keep a copy of any save you care about before you edit it.

These tools were made mainly to help the [decompilation of the game](https://github.com/isidrop101/SoALDecomp), which rewrites its program as readable source code. They are shared for curious players, and for anyone whose own project they can help. The save editor may be the most useful part. You may run into bugs, so take the tools as they are. The code was written by AI.

## What you need

- Your own copy of the game, and a tool to extract the disc. [Dolphin](https://dolphin-emu.org), the GameCube emulator, can do it.
- About 3.5 GB of space for each version of the game, including the extracted disc.
- [Python](https://www.python.org/downloads/) 3.10 or newer. Only 3.13 and 3.15 have been tested.
- [NumPy](https://numpy.org), a Python package. The steps below install it.
- A browser from 2024 or later.
- Linux or Windows. macOS should work too, but has not been tested ([Status](#status)).

## Build and run

1. Extract the disc. In Dolphin, right-click the game and choose Properties, then Filesystem. Right-click the disc and choose Extract Entire Disc.
2. Put the extracted files in a folder named `SkiesOfArcadiaLegendsExtracted`, next to this repository.
3. Open a terminal in this repository's folder and install NumPy.

   On Linux and macOS, this puts it in a folder named `.venv`. In a new terminal, run the second line again before the other commands. If the first line fails on Debian or Ubuntu, install the `python3-venv` package.

   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   python3 -m pip install numpy
   ```

   On Windows:

   ```powershell
   py -m pip install numpy
   ```

4. Build the viewer's data. This takes a few minutes, and the first build also unpacks the game's files into the extracted disc's folder. On Windows, type `py` instead of `python3` here and in every command below.

   ```sh
   python3 viewer/build.py
   ```

5. Start the server. It opens the viewer in your browser, and only your computer can reach it. Press Ctrl+C in the terminal to stop it.

   ```sh
   python3 viewer/serve.py --open
   ```

`python3 viewer/serve.py --help` lists the other options, such as the port and the folders the save editor may use.

The viewer can also show how long each sound effect is, and hide the empty ones. For that, run this once. It uses about 30 minutes of processor time, spread over most of your cores:

```sh
python3 viewer/build.py lengths
```

### Versions and languages

The tools read the version from the disc, and each version keeps its own data. If the disc is in another folder, set `SOA_DISC` to that folder before both commands.

The Japanese version shows the English name next to most names. The European version is in English by default; set `SOA_LANG` to `french`, `german` or `spanish` for another language. On Linux and macOS:

```sh
export SOA_DISC=../MyEuropeanDisc SOA_LANG=french
python3 viewer/build.py
python3 viewer/serve.py --open
```

On Windows, in PowerShell:

```powershell
$env:SOA_DISC = "../MyEuropeanDisc"
$env:SOA_LANG = "french"
py viewer/build.py
py viewer/serve.py --open
```

### Your saves

The save editor opens `.gci` files, one for each save. Choose "Open a save", or drop the file on the page. Your file is not changed: you download an edited copy.

To get a `.gci` file from a memory card in Dolphin, choose Tools, then Memory Card Manager, pick the save and export it. The edited copy is imported the same way.

If the memory card is set to "GCI Folder" in Dolphin, its saves are also listed by themselves, for all three versions. For these, "Save as" writes an edited copy into the folder `soa-edited` in your Documents. The original changes only if you tick "Overwrite the original", and a backup is made next to it first.

If you keep a backup of your saves, put `soa-dolphin-saves-backup` in the name of its folder. The editor never writes there.

There is also a command-line editor, which does not need NumPy:

```sh
python3 tools/gamedata/saveedit.py --help
```

### Sound names

Each sound's name is marked with its source: given by hand, from the game's code, from the scene or place that plays it, or a guess. A better name typed in the viewer is saved in `names/asset_labels.tsv`.

## What is in it

| Path | What |
|---|---|
| [`viewer/web/`](viewer/web) | The viewer's page, in plain HTML, CSS and JavaScript |
| [`viewer/*.py`](viewer) | The build, the server and a test of the save editor's safety rules |
| [`tools/gamedata/`](tools/gamedata) | Readers for the disc's file formats, and the command-line save editor |
| [`names/`](names) | Names and notes about the game's files, flags and sounds, some of them guesses |
| [`tables/`](tables) | Names and numbers read from the American version: items, stats, prices, positions, and which script uses which flag |
| `viewer/web/data/`, `.cache/` | Made from your disc, and never committed |

## Status

All three versions build and open. These are the known weak points:

- Japanese and European saves have only been tested with American saves given the other version's header, because no real ones were available. Be more careful with those.
- German and Spanish have not been built in full. Only a few of their scripts were compared with the American ones.
- Windows has only been tested through Wine on Linux, with the American version. macOS has not been tested.
- The notes on flags, story steps and sounds are in English for every version. They were written from the American version.
- The music and most sound effects are kept as notes on the disc, and the viewer plays them itself. The result is close to the game, not identical: reverb and chorus are missing.
- Some flag meanings are not certain: 54 of the 317 story steps are only `likely`. Each flag has a status in `names/flags.tsv`: `proven`, `confirmed` (seen in the game), `likely` or `candidate`.
- A few files in `tables/`, such as `zones.json`, were made with scripts that are not in this repository.
- The walkthrough covers only the start of the game.

## Credits

- [AxioDL/musyx](https://github.com/AxioDL/musyx), the decompilation of the game's sound driver: `tools/gamedata/musyx.py` is a port of parts of it.
- The [Skies of Arcadia Wiki](https://skiesofarcadia.fandom.com): its stat tables were used to match most of the English enemy names.
- [Shotgunnova's guide on GameFAQs](https://gamefaqs.gamespot.com/dreamcast/197237-skies-of-arcadia/faqs/66931), for the Dreamcast version: the order of the walkthrough's parts and a few of its notes.

## License

Our own work is under the MIT license ([`LICENSE`](LICENSE)). It does not cover what comes from the game: the names and numbers in `tables/` and `names/`, and what the screenshots show. The game belongs to SEGA. This is a fan project with no connection to SEGA.
