# ComputeTorrent Design System Audit

Extracted directly from the existing **Web Portal** (`01-submitter-portal/styles/globals.css`, `01-submitter-portal/pages/login.tsx`, `01-submitter-portal/components/AppLayout.tsx`, `01-submitter-portal/components/StatusBadge.tsx`, `01-submitter-portal/components/UI.tsx`) and **Desktop Provider App** (`08-provider-node/05-desktop-app-shell/provider_views.py`, `desktop/05-desktop-app-shell/provider_views.py`).

## 1. Color Palette & CSS Variables

### Dark Mode (`[data-theme=dark]` & `[data-theme=system]` dark preference)
| Token / Variable | Hex Value | Desktop Equivalent (`provider_views.py`) | Usage |
|---|---|---|---|
| `--bg` | `#131720` | `BG[1] = '#131720'` | App canvas & page background |
| `--surface` | `#1b202c` | `SURFACE[1] = '#1b202c'` | Cards, panels, sidebar, topbar, modals, inputs |
| `--subtle` | `#202633` | — | Table headers, hover rows, code blocks, empty symbol box |
| `--ink` | `#e9edf5` | `INK[1] = '#e9edf5'` | Primary headings, labels, body copy |
| `--muted` | `#a7b1c3` | `MUTED[1] = '#a7b1c3'` | Secondary copy, eyebrows, table metadata |
| `--border` | `#343d4d` | `BORDER[1] = '#343d4d'` | 1px card/table/input borders |
| `--accent` | `#b0aaff` | `ACCENT[1] = '#b0aaff'` | Primary purple accent, active nav text, links, meters |
| `--accent-soft` | `#343057` | `SOFT[1] = '#343057'` | Selected nav background, checked option cards, avatar chips |
| `--green` | `#77d8b7` | `GREEN[1] = '#77d8b7'` | Healthy/Online/Completed/Positive states |
| `--red` | `#ffafb3` | `RED[1] = '#ffafb3'` | Failed/Revoked/Error states |
| Warning | `#f0cc79` | `WARNING[1] = '#f0cc79'` | Pending/Attention badges |

### Light Mode (`:root`) & Fixed Brand Accents
| Token / Variable | Hex Value | Desktop Equivalent | Usage |
|---|---|---|---|
| `--bg` | `#f6f7f9` | `BG[0] = '#f6f7f9'` | Light mode background |
| `--surface` | `#ffffff` | `SURFACE[0] = '#ffffff'` | Light mode surface |
| `--subtle` | `#f9fafb` | — | Light mode subtle fill |
| `--ink` | `#202532` | `INK[0] = '#202532'` | Light mode primary text |
| `--muted` | `#697386` | `MUTED[0] = '#697386'` | Light mode muted text |
| `--border` | `#e5e8ee` | `BORDER[0] = '#e5e8ee'` | Light mode borders |
| `--accent` | `#5750d5` | `ACCENT[0] = '#5750d5'` | Primary purple CTA button (`hover: #4942be`) |
| `--accent-soft` | `#eeedff` | `SOFT[0] = '#eeedff'` | Light mode soft purple tint |
| `--green` | `#13775e` | `GREEN[0] = '#13775e'` | Light mode positive |
| `--red` | `#b13e42` | `RED[0] = '#b13e42'` | Light mode negative & `.button.danger` |
| Brand Indigo | `#252a43` / `#262a43` | — | `.login-story` hero panel & `.brand-mark` badge |
| Focus Ring | `#8c85f5` | — | `:focus-visible` (`3px solid #8c85f5; outline-offset: 3px`) |

## 2. Typography
- **Body / UI (`--font-sans`)**: `'DM Sans', system-ui, sans-serif` (14px base, 1.6 line-height; Desktop uses `"Segoe UI"`).
- **Display / Headings (`h1, h2, h3`, `.brand`, `.metric-value`)**: `Manrope, var(--font-sans)`
  - `h1`: `28px`, weight `800`, letter-spacing `-1px` (Auth/Hero `44px`–`48px`, letter-spacing `-1.8px` to `-2px`)
  - `h2`: `16px`, weight `800`, letter-spacing `-0.3px`
  - `h3`: `14px`, weight `700`
  - `.eyebrow`: `9px`, weight `700`, letter-spacing `1.5px`, uppercase
- **Monospace (`code`, `.mono`)**: `ui-monospace, SFMono-Regular, Consolas, monospace` (`12px`)

## 3. Core Component Classes & Spacing
- **Shell & Navigation**: `.app-shell`, `.sidebar` (`236px` fixed), `.workspace-main` (`margin-left: 236px`), `.topbar` (`66px`), `.page-content` (`max-width: 1630px; padding: 36px`), `.nav-group`, `.nav-item`, `.nav-item.selected`, `.workspace-switch`, `.brand`, `.brand-mark`.
- **Cards & Panels**: `.panel` (`border-radius: 9px`, `box-shadow: var(--shadow)`), `.section-head` (`21px 24px`), `.panel-body` (`24px`), `.metrics` (4-column KPI grid), `.metric` (first child highlighted with `border-top: 2px solid var(--accent)`), `.hero-strip`, `.node-stage`, `.model-option` (card radio selector with `:has(input:checked)` purple outline & soft purple fill).
- **Buttons**: `.button` (`#5750d5` bg, `6px` radius, `36px` min-height), `.button.secondary`, `.button.small`, `.button.danger` (`#b13e42`), `.text-link`.
- **Tables & Status**: `.table-wrap`, `.toolbar`, `.search`, `.pagination`, `.badge` (`.positive`, `.negative`, `.attention`, `.neutral`) with `.badge-dot`.
- **Auth & Public Views**: `.login-layout` (`1.1fr 1fr` split), `.login-story`, `.login-form`, `.public-shell`, `.public-header`, `.landing-hero`, `.feature-grid`, `.role-grid`, `.hub-grid`.
