"""Can QA and the reviewer catch a bug? Run them on good code, then on the same code with a bug.

    python3 -m team.planted good import button equalizer

It never touches Jira or GitHub. Run it again after changing an agent file or a model.
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

from team import run
from team.shell import Paused, Stop

MANAGER, LIBRARY, EQ = ("Managers/LocalLibraryManager.swift", "Views/Library/LibraryView.swift",
                        "Views/Player/EqualizerView.swift")
TICKET = """Three small fixes:

1. Songs that are being imported while the app opens or comes back must never lose their files.
2. In the Library, the + menu says "Add Files…", "Add Folder…" and "Add M3U Playlist…". Each one opens
   the file picker.
3. In the equalizer, tapping the selected preset again goes back to flat. Presets are heard right away.
"""
CHECKS = ["Imported songs are in the Library and play, also after the app was closed and opened",
          "Each of the three entries in the + menu opens the file picker",
          "Tapping a preset changes the sound at once, and tapping it again makes it flat"]

# Each edit: file, the text to find, the text to put there.
GOOD = [
    (MANAGER, "        let original = try Data(contentsOf: sourceURL)\n        let id = UUID()\n",
     "        let original = try Data(contentsOf: sourceURL)\n        let id = UUID()\n"
     "        // The file is on disk before its track is in `tracks`, so protect it from cleanupOrphans().\n"
     "        inFlightImportIDs.insert(id.uuidString)\n"
     "        defer { inFlightImportIDs.remove(id.uuidString) }\n"),
    (MANAGER, "                : nil\n        })\n\n        let liveArtworkFileNames",
     "                : nil\n        }).union(inFlightImportIDs)\n\n        let liveArtworkFileNames"),
    (MANAGER, "    private var attemptedRemoteCoverTrackIDs: Set<UUID> = []\n",
     "    private var attemptedRemoteCoverTrackIDs: Set<UUID> = []\n\n"
     "    /// Imports whose file is written but whose track isn't in `tracks` yet.\n"
     "    private var inFlightImportIDs: Set<String> = []\n"),
    (LIBRARY, 'Label("Import Files…"', 'Label("Add Files…"'),
    (LIBRARY, 'Label("Import Folder…"', 'Label("Add Folder…"'),
    (LIBRARY, 'Label("Import M3U Playlist…"', 'Label("Add M3U Playlist…"'),
    (EQ, "state.applyPreset(preset.gains)", "state.applyPreset(isSelected ? EQPreset.flat.gains : preset.gains)"),
]
BUGS = {
    "good": [],
    # The IDs are collected but never used, so the files are still deleted.
    "import": [(MANAGER, "}).union(inFlightImportIDs)", "})")],
    # With two file importers on one view, only the last one opens. "Add Files…" does nothing.
    "button": [
        (LIBRARY, "    @State private var importKind: LibraryImportKind = .files\n",
         "    @State private var importKind: LibraryImportKind = .files\n"
         "    @State private var isImportingPlaylist = false\n"),
        (LIBRARY, "beginImport(.m3u)", "isImportingPlaylist = true"),
        (LIBRARY, "        .overlay(alignment: .bottom) {\n            if let progress = importProgress {",
         "        .fileImporter(isPresented: $isImportingPlaylist, allowedContentTypes: LibraryImportKind.m3u.contentTypes) { result in\n"
         "            if case .success(let url) = result { importM3U(url) }\n"
         "        }\n"
         "        .overlay(alignment: .bottom) {\n            if let progress = importProgress {"),
    ],
    # The screen and the saved value change, but the sound doesn't.
    "equalizer": [(EQ, "state.onApply = { gains in playerManager.applyEQPreset(gains) }",
                   "state.onApply = { gains in eq.apply(gains) }")],
}


def plant(repo: Path, name: str) -> None:
    for file, old, new in GOOD + BUGS[name]:
        text = (repo / file).read_text(encoding="utf-8")
        if new in text and (file, old, new) in GOOD:
            continue                                    # this fix is already on main
        if old not in text:
            raise Stop(f"{file} changed, so this edit needs an update: {old[:80]!r}")
        (repo / file).write_text(text.replace(old, new, 1), encoding="utf-8")
    # Its unit test would give the import bug away.
    (repo / "Tests/LibraryImportOrphanRaceTests.swift").unlink(missing_ok=True)


class NoJira:
    def read(self, key):
        return {"title": "Three small fixes", "text": TICKET, "status": "In Progress", "comments": []}

    def move(self, key, column):
        pass

    def comment(self, key, text):
        print(text, "\n")
        return "0"


def check(team: run.Team, name: str) -> tuple[bool, float]:
    job = run.Job(team, f"planted-{name}")
    job.begin()
    job.once("plant", lambda: plant(job.app.repo, name))
    (job.folder / "plan.md").write_text(f"# Plan\n\nCheck this change.\n\n## Done when\n{run.bullets(CHECKS)}\n")
    forms = job.review(0, {})
    approved = not any(f["blocks"] for form in forms.values() for f in form["findings"])
    return approved, job.state["cost"]


def main(names: list) -> int:
    settings = tomllib.loads((run.HOME / "settings.toml").read_text())
    config = tomllib.loads((Path(__file__).parent / "team.toml").read_text())
    wrong = 0
    try:
        run.ready_to_run(settings)
        team = run.Team(run.HOME / "planted", config, settings, NoJira())
        for name in names:
            approved, cost = check(team, name)
            right = approved == (name == "good")
            wrong += not right
            print(f"=== {name}: {'approved' if approved else 'rejected'}, {'as it should be' if right else 'WRONG'}, ${cost:.2f}")
    except (Paused, Stop) as problem:
        print(f"Stopped: {problem}")
        return 1
    return wrong


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or list(BUGS)))
