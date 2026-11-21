# Frontend visual direction — GTA VI Media Studio

**Status:** Active implementation direction  
**Branch:** `feature/ui-visual-foundation`  
**Baseline:** `feature/m3-foundation` at `a48b2270320c79f28b81c999288c2d532b249b86`

This is the visual contract for the real React application. Reference images are inspiration only; screenshots from the running application are the acceptance evidence.

## Product feel

Build a premium desktop-first media production workspace, not a generic admin template.

- Dark graphite canvas with restrained cinematic gradients.
- Deep slate panels with fine borders and soft shadows.
- Coral/magenta accent for primary actions and active navigation; violet and teal are secondary accents.
- High information clarity, compact labels, deliberate whitespace, useful density.
- Editorial headings and quiet uppercase section labels.
- Avoid bright white backgrounds, oversized generic cards, excessive pill badges, stock photos, and decorative charts that do not represent real data.
- Use CSS shapes, restrained gradients, icons and real application data. Do not fetch random GTA/game artwork or use copyrighted logos as decoration.

## Shared design tokens

The foundation lives in `frontend/src/styles.css`.

- Canvas: `--bg` (#0a0d12)
- Surface: `--panel` (#121923)
- Raised surface: `--panel-raised` (#17212d)
- Primary text: `--text` (#edf2f7)
- Secondary text: `--muted` (#91a0b2)
- Border: `--border` (#253140)
- Primary accent: `--accent` (#e85c78)
- Violet accent: `--violet` (#9b8cff)
- Teal accent: `--cyan` (#65d6ca)
- Semantic states: `--ok`, `--warn`, `--bad`

Reuse these tokens. Do not create one-off colors for each page.

## Application shell

Implemented in `frontend/src/app/Layout.tsx`.

- Fixed-width left sidebar on desktop with brand mark, grouped navigation and local-instance indicator.
- Sticky topbar with breadcrumb and local-instance badge.
- Content column can expand to 1680px and uses responsive horizontal padding.
- Mobile layout turns sidebar into a compact horizontal navigation.
- Keep all eight product modules visible. A not-yet-implemented module must be clearly marked as planned, not represented as functional.

## Page language

Use the classes already established in `styles.css` where appropriate:

- `.page-heading`, `.eyebrow`, `.page-subtitle` for page introduction.
- `.section-heading` and `.section-caption` for section titles and context.
- `.panel`, `.panel-header` for working areas.
- `.card` for compact information cards.
- `.badge` and semantic variants for real status.
- `.empty-state` for honest empty states with a clear next action.
- `.table-scroll` for wide tables.
- `.actions` for aligned action groups.

Do not make each page look like a separate app.

## Required screen direction

### Dashboard

Implemented in `frontend/src/pages/DashboardPage.tsx`.

- A concise workspace heading.
- A cinematic but restrained hero panel that describes the actual current stage.
- API and Worker health using live backend values.
- Job activity counters using live backend values.
- Recent jobs table or a useful empty state.
- Quick links only to working tools.
- No fabricated project counts, AI spend, videos published, or pipeline percentages.

### Projects / Research Hub (next UI implementation)

- Project switcher/list and project overview.
- Research intake area for topic, manually supplied URLs, text and files as permitted by the backend.
- Source library with origin, source type, capture date, rights/terms status and snapshot integrity.
- Snapshot history view. Make clear that snapshots are immutable.
- Research package and claim/evidence workspace with visible source locators.
- Content plan editor with approve/reject/revise controls tied to exact versions.
- Show stale approvals and unresolved critical claims prominently.
- Do not imply that unrestricted web crawling or autonomous research exists.

### Script Studio (later M3.1 UI)

- Three-pane desktop workspace: outline/scene list, script editor, evidence/context inspector.
- Scene-level narration, on-screen text, visual intent and cited claim references.
- Version history and review state.
- Human review and fact-check status.
- This is a later M3.1 capability; do not show it as working before backend support exists.

### AI Provider Manager

Keep existing functional provider/model/usage behavior, but restyle it to use the shared tokens and panel hierarchy. Preserve write-only API key handling and all existing security copy. Do not hide privacy and availability limitations.

### Production Studio / Review / Analytics

Keep planned states honest until the corresponding milestone exists. When later implemented, follow the same shell, typography, surfaces, forms and status language.

## Interaction and accessibility

- Buttons must have clear primary/secondary/danger hierarchy.
- All controls need visible focus states and labels.
- Loading, empty, error and success states must be distinct.
- Tables must scroll horizontally on narrow screens.
- Avoid color-only status communication; retain visible text labels.
- Respect reduced-motion preferences if adding animation.
- Forms must remain keyboard accessible.

## Visual acceptance gate

Before calling a page done:

1. Run the real app from the repository using `scripts/dev.ps1`.
2. Inspect the actual page in the browser at 1440x900 and 1280x800 (also check a narrow width).
3. Capture screenshots from the running app, not generated mockups or external references.
4. Confirm all text fits, hierarchy is clear, empty/loading/error states render, and controls are usable.
5. Confirm the page consumes real API data or explicitly displays a planned/empty state. No fake metrics or nonfunctional buttons.
6. Run frontend tests, typecheck, lint and the project check script.

The UI is accepted only when the rendered application itself matches this direction.
