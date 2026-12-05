# ClearPath UI rules for factory workers

Credit for the polish pass: [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky, CC BY 4.0.

## Two rules

1. **Motion first.** Build UI primarily from components on [DesignBookmark Motion](https://designbookmark.com/motion). Prefer free components you can copy as HTML/CSS/JS. For Kokonut UI and SmoothUI, use their install commands in the React app. Port look and motion into static pages when there is no build step.
2. **Unslop last.** After the screen works, run the heydamir/unslop skill as a final pass so the UI does not read as generic AI chrome. Quiet surfaces. One accent. No purple gradients, glows, emoji icons, or uppercase tracked labels.

## Direction (locked for ClearPath)

- **Product.** Government pack for a generic app factory (not one shipped app). Example generated output: once-only benefits with citizen MCP; certificate-request is the swap demo.
- **Character.** Calm, exact, civic.
- **World.** County office forms, fluorescent daylight, stamped paperwork.
- **Moments.** Gate scoreboard figures. Red→green repair timeline.
- **Signature.** Flat ink-stamp status mark beside each gate. No glow.

## Palette and type

- Light graphite neutrals for surfaces and text roles.
- One ink / cobalt accent for selection and the one figure that matters.
- Toned semantic green and red for pass / fail only.
- Interface: IBM Plex Sans. Figures and meta: IBM Plex Mono.
- Spacing on a 4px grid. Nested radii. Respect `prefers-reduced-motion`.

## Components to use now (free)

| Need | Component | Source | How to add |
| --- | --- | --- | --- |
| Key figures | Stat card (numbers only, no sparkline) | DesignBookmark | Copy code / Copy for Claude |
| Rolling counts | Odometer | DesignBookmark | Copy code |
| Pipeline stages | Step progress | DesignBookmark | Copy code |
| Filter views | Segmented control, Tab pill | DesignBookmark | Copy code |
| Gate checklist | Checkbox list | DesignBookmark | Copy code |
| Deploy confirmation | Loading to success | DesignBookmark | Copy code |
| Worker activity | Agent steps (AI Loading) | Kokonut UI | `npx shadcn@latest add @kokonutui/ai-loading` |
| Fail alerts | Notification stack | Kokonut UI | `npx shadcn@latest add @kokonutui/notification-stack` |
| Gate / tool confirm | Tool approval | Kokonut UI | `npx shadcn@latest add @kokonutui/ai-tool-approval` |
| Task plan | Task list | SmoothUI | `npx smoothui-cli add ai-task-list` |

The factory dashboard at `gov/demo/dashboard.html` loads `./motion-widgets.js` and ports free + Pro Motion into one static file. Match that shell when you build the ClearPath app.

## DesignBookmark Pro (integrated on factory dashboard)

Pro Motion behaviors are ported in `gov/demo/motion-widgets.js` (vanilla IIFE, shared spring loop). Spring stiffness and damping match the official Motion components. **Do not commit** vendor “Copy for Codex” prompt files or full Pro HTML dumps to the repo.

| `data-motion-component` | Pro source | Role on scoreboard |
| --- | --- | --- |
| `thinking-sphere` | [Thinking sphere](https://designbookmark.com/motion/thinking-sphere) | Factory **running** when any task has an open attempt |
| `morph-island` | [Morph island](https://designbookmark.com/motion/morph-island) | Live **gate red/green** pill (fail / run / pass) |
| `storage-meter` | [Storage meter](https://designbookmark.com/motion/storage-meter) | **Gate pass ratio** bar (G1–G4 segments + %) |
| `file-drop` | [File drop](https://designbookmark.com/motion/file-drop) | **Fixture bundle** upload demo (YAML/JSON; no server upload) |
| `command-palette` | [Command palette](https://designbookmark.com/motion/command-palette) | **Jump** to view filter, task row, or failed gate (⌘K) |

Mount points live in `gov/demo/dashboard.html`. After the JSONL loads, `MotionDashboard.updateFromLog(events)` drives sphere, island, and meter from gate results.

**Skipped:** Goo thinking (redundant with compact thinking sphere for this demo).

## Unslop checklist (must pass before ship)

- [ ] One bright moment. Quiet chrome everywhere else.
- [ ] No hue gradients, glow, emoji-as-icon, or gradient text.
- [ ] Sentence case labels. Weights 400–600.
- [ ] Stat cards are label + figure + change only.
- [ ] Equal list rows share one height and gap.
- [ ] Motion explains state change. No looping pulse on static chrome.
