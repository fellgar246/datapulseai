# DataPulse AI — UI Guidelines

> Interface rules for the Next.js console (`apps/web`). They define **how** each screen should look and behave.
> Every rule has an ID `UI-<AREA>-<nn>` so it can be cited in issues, prompts and pull request reviews.

| Field | Value |
|---|---|
| Version | 0.2.0 |
| Date | 2026-11-27 |
| Applies to | The web console (`apps/web`) and any future UI |
| UI stack | Next.js (App Router) · TypeScript · Tailwind · shadcn/ui · lucide-react |
| References | Mobbin screens cited in §2 |

---

## Contents

1. [Principles](#1-principles)
2. [Analyzed references](#2-analyzed-references)
3. [Visual foundations](#3-visual-foundations)
4. [Layout and navigation](#4-layout-and-navigation)
5. [Screen patterns](#5-screen-patterns)
6. [Components](#6-components)
7. [Interface states](#7-interface-states)
8. [Data visualization](#8-data-visualization)
9. [AI and agent UX](#9-ai-and-agent-ux)
10. [Content and microcopy](#10-content-and-microcopy)
11. [Accessibility](#11-accessibility)
12. [Keyboard and shortcuts](#12-keyboard-and-shortcuts)
13. [Implementation](#13-implementation)
14. [UI review checklist](#14-ui-review-checklist)
15. [Open decisions](#15-open-decisions)

---

## 1. Principles

| # | Principle | What it means in practice | Inspiration |
|---|---|---|---|
| P1 | **Calm by default, color for meaning** | The interface is neutral (grays); color appears only for status, severity or the primary action. If everything is colorful, nothing stands out. | Linear, incident.io |
| P2 | **Status first** | Every screen answers "is it healthy?" at the top left before showing detail. | Supabase Observability |
| P3 | **The agent works in plain sight** | Every agent step (reasoning, tool, result) is visible, expandable and shows its duration and cost. No black boxes. | Browserbase, LangSmith |
| P4 | **The human decides, unambiguously** | Actions that change data have their own review screen, with a diff, a dry-run and an explicit decision. Nothing is ever approved by accident. | Graphite, Hex review |
| P5 | **Every claim links to its evidence** | A number, a hypothesis or a citation leads to its query, its lineage node or its document in one click. | Sentry, Databricks |
| P6 | **Useful density** | It is a work tool for engineers: compact tables, monospaced type for IDs and data, little decorative space. | Linear, Datadog-style tools |
| P7 | **Keyboard first** | Everything can be done without a mouse; `⌘K` reaches any place. | Linear, Vapi, Superhuman |

---

## 2. Analyzed references

Mobbin screens reviewed and what we take from each one. Links open the screen on Mobbin.

### 2.1 Overview and observability

| Reference | What we take | What we avoid |
|---|---|---|
| [Supabase · Observability overview](https://mobbin.com/screens/704ea722-33ea-44f5-ba70-03005b33a9f9) | Row of KPI cards with small-caps labels; "Service Health" grid with a mini chart and a text summary ("0.43% errors") per service; range selector and Refresh button at the top right | — |
| [Vercel · Observability](https://mobbin.com/screens/38a44719-a4b0-482b-bb40-283eec56ebd4) | Cards with a chart and an arrow to drill down; empty state inside the card ("No invocations in this time range") | Upsell banners |
| [Grok · Usage observability](https://mobbin.com/screens/1b4f7418-f5a7-49b8-b05e-27f46d26e74e) | p50/p90 in monospace; "Not enough data to display a trend" message instead of an empty chart | — |
| [Braintrust · Cost and quality dashboard](https://mobbin.com/screens/ed03194f-3d9c-4190-b0b2-dbff3ad4a255) | LLM cost, token and latency cards with a legend and totals below the chart (model for the agents dashboard) | — |
| [Sentry · Explore traces](https://mobbin.com/screens/6ab05b5f-3384-492f-882b-bf2aa462a2f8) | Synchronized chart + table with "Visualize / Group by / Sort by" controls | Too many panels in one view |
| [Better Stack · Monitor](https://mobbin.com/screens/a6fefc36-f40b-4a53-9bd9-f1199becd668) | Availability table per period below the chart; well-executed dark mode | — |

### 2.2 Incidents

| Reference | What we take | What we avoid |
|---|---|---|
| [incident.io · Incidents list](https://mobbin.com/screens/737fac38-b7a6-4559-84b1-b6d9802faab4) | Clean table: gray ID, title, severity badge with a bars icon, status badge with an icon, duration and date; only "Critical" uses a solid red background | — |
| [incident.io · Incident detail](https://mobbin.com/screens/fe969887-afe1-41ae-991e-cda75c5a50d7) | Timeline with time on the left, day separators and gaps ("2 hours later…"); right-hand properties panel with roles, links and "Timestamps and durations" | — |
| [Better Stack · Incident timeline](https://mobbin.com/screens/4c651809-caad-4824-af3f-248d63e18c2a) | Comment box above the timeline; events with avatar, actor and right-aligned timestamp; values in monospace | — |
| [Sentry · Issue detail](https://mobbin.com/screens/44f8570c-f154-4173-a40b-06d1adba7f00) | Split primary action ("Resolve ▾"); side panel with an AI "Initial guess" and a "Find Root Cause" button (a direct analog of our RCA) | Excessive density above the fold |
| [Linear · Issue detail](https://mobbin.com/screens/62c94bcd-0559-4356-9d0e-bce71c021d88) and [Linear · Issues](https://mobbin.com/screens/be6c4ee4-aa93-42b4-89b3-dcfc8386f022) | Properties in a side card; grouping by status with counts; floating action bar when several rows are selected | — |
| [Relevance AI · Tasks](https://mobbin.com/screens/7690aff3-4875-4930-9b99-52e52a7f0b07) | Saved views as tabs with counts ("To review 4", "Escalated", "Errored"); two-column attribute filter; "Pending approval" status | — |
| [Vapi · Monitors](https://mobbin.com/screens/34079984-55ad-40d8-8438-4aee7c8841e0) | Filter with selected chips and search inside the popover; summary with title + secondary description in the same cell | — |

### 2.3 Agents and traces

| Reference | What we take | What we avoid |
|---|---|---|
| [Browserbase · Agent run](https://mobbin.com/screens/ea823985-9a01-448b-816e-2e97782e435e) | Header with status, duration and number of steps; mini timeline of steps; step list with a type badge (Prompt / Reason / Tool) and time on the right; expandable JSON input/output | — |
| [LangSmith · Trace](https://mobbin.com/screens/530a288a-6583-435f-8df7-dc6a87393516) | Span tree with latency and tokens/cost per node; detail panel with Input / Output / Attributes tabs | — |
| [StackAI · Run details](https://mobbin.com/screens/5ef8b027-f8ea-4a46-9c11-ab04084430c2) | Waterfall view of timings per node; tokens as three figures (Input / Output / Total) | — |
| [Vapi · Composer](https://mobbin.com/screens/395abbd5-9340-4079-9319-92d9c5d443b4) | Tool calls as compact cards with a "Success" badge and collapsible Request/Response | — |
| [Adaline · Playground](https://mobbin.com/screens/34205379-c6d1-4346-9601-ed6f253c932b) | Tool errors visible inline with their payload | — |

### 2.4 Review and approval

| Reference | What we take | What we avoid |
|---|---|---|
| [Graphite · Review changes](https://mobbin.com/screens/b16e3604-0116-4db7-8fbe-effb138c49d6) | Review box at the end with explicit Comment / Request changes / Approve options and a "Submit review" button | — |
| [Hex · Notebook review](https://mobbin.com/screens/b6d30984-785d-4ae1-a740-986428e63945) | Diff that includes the data result (table) next to the code; "Add your review" side panel describing each option | — |
| [GitLab · Commit diff](https://mobbin.com/screens/929d4521-5bcf-46c2-a38f-ecd3614ca40a) | "+23 −0" summary; Inline / Side-by-side toggle | — |
| [Replit · Review changes](https://mobbin.com/screens/e92dd0ec-6660-4610-930a-38900c351734) | "Ready for review" card with a natural-language summary and Cancel / Apply actions | Applying with a single click without a risk confirmation |

### 2.5 Lineage and graphs

| Reference | What we take | What we avoid |
|---|---|---|
| [incident.io · Catalog graph](https://mobbin.com/screens/a9d57162-52d3-4f8b-a5a2-4159869c5532) | Canvas with a dotted background; floating controls panel (type, roots, filters, "Expand a level deeper"); nodes as cards with counts | — |
| [Supabase · Schema visualizer](https://mobbin.com/screens/7cba75b0-973e-469d-a078-3d2794491701) | Table nodes with columns and types (basis for column-level lineage); minimap; "Auto layout"; icon legend at the bottom | — |
| [PlanetScale · Cluster dashboard](https://mobbin.com/screens/d8d653d4-af5d-4e41-ac4d-62b442ca3093) | Nodes with metrics inside (CPU, Mem) and a metrics drawer on selection | — |
| [Databricks · Pipeline graph](https://mobbin.com/screens/8690a37b-4abd-4c9b-9a1c-ef65f1f100f9) | Left-to-right graph of materialized views next to the code | — |
| [Profound · Citation graph](https://mobbin.com/screens/fa73c906-5d35-4a43-92fb-aac702362e47) | — | **Anti-pattern:** "hairball" force-directed graph where a dependency is impossible to follow |

### 2.6 SQL and data assistant

| Reference | What we take | What we avoid |
|---|---|---|
| [Supabase · SQL editor](https://mobbin.com/screens/61b54fd0-2ff2-41b0-8719-1dad0937ca7a) and [Supabase · Assistant inline](https://mobbin.com/screens/6fb42178-1b05-4f90-b037-b2b9bbc3d452) | Editor on top, results below with Results / Explain / Chart tabs; role visible next to the Run button; inline AI prompt in the editor ("Generate ⏎ / Cancel Esc") | — |
| [Snowflake · Worksheet + CoCo](https://mobbin.com/screens/b75e96e1-03c1-4d5e-babe-3a615b3e1ff1) and [Snowflake · Results](https://mobbin.com/screens/e5915c30-491a-4154-b13f-dfe5f25e6428) | Assistant in a right panel that shows its steps ("Read Untitled.sql"); per-column profile (distribution) in the results header; rows and ms visible | — |
| [Databricks · SQL editor](https://mobbin.com/screens/11f4490f-59fb-465d-a8b3-fc58014b0e7a) | Results footer "4 s 890 ms · 10 rows returned · Refreshed 7 seconds ago"; type icons per column | — |
| [Stripe · Sigma](https://mobbin.com/screens/571b2c08-7333-439e-94fa-40a3c25104ed) | Fixed "powered by AI and might contain errors" notice below the editor | — |

### 2.7 Data quality, rules and global navigation

| Reference | What we take | What we avoid |
|---|---|---|
| [Databricks · Data quality monitoring](https://mobbin.com/screens/1048f08c-8bc0-4b4f-b7d5-659cd5a77f97) | "Healthy as of 13 minutes ago" status; freshness with expected window vs. last commit; empty state with a "Create a monitor" CTA | — |
| [Snowflake · Task runs](https://mobbin.com/screens/171529b3-8a48-4397-b9bd-d24879258276) | Runs chart where a selected bar filters the table below | — |
| [Vapi · Command palette](https://mobbin.com/screens/593d7acd-2e16-4365-bcd6-02ce52f48f3b) | Actions / Recent / All pages sections, parent section in gray next to each result, keyboard hints in the footer | — |
| [Superhuman · Command](https://mobbin.com/screens/85dc5994-9360-428d-9092-7425e070ed7f) | Shortcut shown next to each command to teach the keyboard | — |

---

## 3. Visual foundations

### 3.1 Color

shadcn/ui tokens (CSS variables in `globals.css`) mapped to the Tailwind palette. **No component uses hardcoded colors.**

| ID | Rule |
|---|---|
| UI-COL-01 | Neutral **zinc** base. Backgrounds, borders and secondary text come only from this scale. |
| UI-COL-02 | A single accent color: **indigo** (`indigo-600` light / `indigo-400` dark) for the primary action, focus and selection. |
| UI-COL-03 | Status colors are semantic and are not used for decoration. |
| UI-COL-04 | Color is **never** the only signal: it always comes with an icon and text. |
| UI-COL-05 | Full support for light and dark mode; the system preference is respected by default. |

**Semantic tokens**

| Token | Light | Dark | Usage |
|---|---|---|---|
| `--status-healthy` | emerald-600 | emerald-400 | Healthy dataset, passed check, resolved incident |
| `--status-warning` | amber-500 | amber-400 | Warning, needs human attention |
| `--status-critical` | red-600 | red-400 | Failure, critical, rollback |
| `--status-info` | sky-600 | sky-400 | In progress, informational |
| `--status-neutral` | zinc-500 | zinc-400 | Unknown, dismissed, no data |

**Severity** (always with a 1–4 bars icon, like incident.io):

| Severity | Bars | Style |
|---|---|---|
| `low` | 1 | Neutral text, no background |
| `medium` | 2 | Amber text, no background |
| `high` | 3 | Orange text, subtle background |
| `critical` | 4 | Solid red background, white text (the only case with a solid background) |

**Incident status** (one entry per state of the incident lifecycle):

| Status | Color | Icon (lucide) |
|---|---|---|
| `open`, `triaging` | info | `CircleDot` |
| `investigating` | info + subtle animation | `Loader` (respects reduced motion) |
| `proposed` | warning ("needs your decision") | `CircleAlert` |
| `approved`, `executing`, `verifying` | info | `CircleArrowRight` |
| `resolved` | healthy | `CircleCheck` |
| `rolled_back` | critical | `Undo2` |
| `escalated` | warning (orange) | `TriangleAlert` |
| `rejected` | neutral | `CircleX` |

### 3.2 Typography

| ID | Rule |
|---|---|
| UI-TYP-01 | **Geist Sans** for the interface and **Geist Mono** for technical data, loaded with `next/font`. |
| UI-TYP-02 | Monospace is mandatory for: IDs (`INC-12`), `node_id`, table and column names, SQL, JSON, hashes and metric values. |
| UI-TYP-03 | Numbers in tables and KPIs use `tabular-nums` so they align. |
| UI-TYP-04 | Tracked small caps only for KPI labels and sidebar section headers (like Supabase). |

| Style | Size / line height | Weight | Usage |
|---|---|---|---|
| `display` | 24 / 32 | 600 | Page title |
| `title` | 18 / 28 | 600 | Section or incident title |
| `body` | 14 / 20 | 400 | General text (base size) |
| `body-strong` | 14 / 20 | 500 | Emphasized cells, labels |
| `caption` | 12 / 16 | 400 | Metadata, timestamps, hints |
| `kpi` | 28 / 32 | 600 mono | KPI card value |

### 3.3 Spacing, shape and elevation

| ID | Rule |
|---|---|
| UI-SPC-01 | 4 px grid. Allowed spacings: 4, 8, 12, 16, 24, 32, 48. |
| UI-SPC-02 | Radius: 6 px for inputs and badges, 8 px for cards and panels, 12 px for dialogs. |
| UI-SPC-03 | Separate with **1 px borders**, not shadows. Shadows are reserved for floating elements (popover, dialog, command palette, toast). |
| UI-SPC-04 | Table density: 36 px rows (compact, default) and 44 px (comfortable, configurable). |
| UI-SPC-05 | 16 px lucide icons inline with text and 20 px in icon buttons; 1.5 stroke. |

---

## 4. Layout and navigation

### 4.1 App shell

```
┌───────────┬──────────────────────────────────────────────────────────────┐
│ DataPulse │  Incidents / INC-12            [SIMULATION] [Last 24h ▾] ⌘K 👤│  ← 48 px top bar
│           ├──────────────────────────────────────────────────────────────┤
│ MONITOR   │                                                  │           │
│ Overview  │   Main content                                   │ Proper-   │
│ Incidents │   (fluid; long text max 768 px)                  │ ties      │
│ Approvals2│                                                  │ panel     │
│ EXPLORE   │                                                  │ 320 px    │
│ Lineage   │                                                  │ (on       │
│ SQL       │                                                  │ detail    │
│ CONFIGURE │                                                  │ pages)    │
│ Rules     │                                                  │           │
│ Simulator │                                                  │           │
│ ───────── │                                                  │           │
│ user/role │                                                  │           │
└───────────┴──────────────────────────────────────────────────┴───────────┘
  240 px (collapsible to 56 px)
```

| ID | Rule |
|---|---|
| UI-LAY-01 | 240 px sidebar, collapsible to 56 px (icons only, with tooltips). Groups: **Monitor** (Overview, Incidents, Approvals), **Explore** (Lineage, SQL Assistant), **Configure** (Rules, Simulator). |
| UI-LAY-02 | Items with pending work show a counter: open incidents and the user's pending approvals (like Better Stack). |
| UI-LAY-03 | 48 px top bar: breadcrumbs on the left; on the right, environment badge, global time range selector, `⌘K` and the user menu with the user's role visible. |
| UI-LAY-04 | Environment badge always visible (`SIMULATION` locally, `DEMO · AWS` when deployed to AWS), styled like Supabase's `PRODUCTION` badge. |
| UI-LAY-05 | Detail pages use two columns: main content + a 320 px properties panel on the right (incident.io, Linear, GitLab). |
| UI-LAY-06 | The time range selector is global and reflected in the URL (`?from=&to=`); every view on the page respects it. |
| UI-LAY-07 | Tables, graphs and editors use the full width; running text is limited to 768 px. |
| UI-LAY-08 | Desktop-first design: optimal at ≥ 1280 px, supported at ≥ 1024 px. Below 1024 px the sidebar is hidden and the properties panel moves below the content; Overview, incident detail and Approvals must remain usable on a tablet. |
| UI-LAY-09 | All relevant state lives in the URL (filters, active tab, selected node) so an exact link can be shared. |

### 4.2 Page header

Fixed order: **title** (+ status badge if applicable) → **metadata** on one line (caption) → **actions** on the right, with a single primary action. Secondary actions go in a `⋯` button. Tabs, if any, go below the header and are reflected in the URL.

---

## 5. Screen patterns

### 5.1 Overview

**References:** Supabase Observability, Vercel Observability, Databricks quality.

```
[ Needs your attention ]  2 plans awaiting approval · 1 escalated incident        → 
┌ DATASETS HEALTHY ┐┌ OPEN INCIDENTS ┐┌ MTTD ┐┌ MTTR ┐
│ 9 / 11           ││ 3  ▲1          ││ 1.4 t││ 18 m │
└──────────────────┘└────────────────┘└──────┘└──────┘
Dataset health
┌ marts.daily_revenue ● Critical   null_rate 31%   ▁▁▂▁█  INC-12 → ┐
┌ staging.stg_orders  ● Warning    volume −38%     ▂▃▂▁▁         → ┐
┌ raw.products        ● Healthy    fresh 12 min    ▂▂▂▂▂           ┐
```

| ID | Rule |
|---|---|
| UI-OVR-01 | At the very top, a **"Needs your attention"** strip only if there are plans to approve or escalated incidents; otherwise it is not shown. |
| UI-OVR-02 | At most 4 KPI cards: healthy datasets, open incidents, MTTD and MTTR. Each one shows a delta against the previous period and links to the filtered view. |
| UI-OVR-03 | Per-dataset health is a list sorted by severity (critical first), with status, the main signal as text ("null_rate 31%"), a sparkline and a link to the incident. |
| UI-OVR-04 | Every block shows "Updated X ago" and respects the global range. |

### 5.2 Incident list

**References:** incident.io list, Relevance AI tasks, Linear issues, Vapi monitors.

| ID | Rule |
|---|---|
| UI-INC-01 | Saved views as tabs with counts: **All · Needs review · Investigating · Escalated · Resolved**. |
| UI-INC-02 | Default columns: `ID` (mono, gray) · Title · Severity · Status · Candidate root (`node_id` mono) · Duration · Opened ago. |
| UI-INC-03 | Filter bar with removable chips (status, severity, dataset, category) and search; filters live in the URL. |
| UI-INC-04 | The whole row is clickable; `j`/`k` move the selection and `Enter` opens it. |
| UI-INC-05 | Multi-select with a floating action bar (like Linear) only for non-destructive actions (assign, re-investigate). |

### 5.3 Incident detail

**References:** incident.io detail, Sentry issue (Initial guess / Find Root Cause), Better Stack timeline.

```
INC-12  Null explosion in customer_id                 [Re-investigate] [⋯]
● Critical  ◐ Proposed · opened 42 min ago · candidate root source.orders
─ Summary ─ Investigation ─ Evidence ─ Lineage ─ Timeline ─
┌ Hypothesis (agent) ────────────────────────────┐ ┌ Properties ──────────┐
│ Root cause   source.orders                     │ │ Status    Proposed   │
│ Category     upstream_bug                      │ │ Severity  Critical   │
│ Confidence   ████████░░ 0.82                   │ │ Blast radius 4 nodes │
│ "customer_id became null for 31% of rows ..."  │ │ Owners   data-commerce│
│ Evidence  4 verified · 1 invalid  →            │ │ Plan     PLAN-7 →    │
└────────────────────────────────────────────────┘ │ Timestamps & durations│
                                                   └──────────────────────┘
```

| ID | Rule |
|---|---|
| UI-DET-01 | Header with ID, title, severity, status and a single primary action that depends on the status (for example `Review plan` when it is `proposed`). |
| UI-DET-02 | Tabs: **Summary · Investigation · Evidence · Lineage · Timeline**. Summary is the default view. |
| UI-DET-03 | The hypothesis card shows the root node (link to lineage), category, confidence (number + bar), explanation and the count of verified and invalid evidence. |
| UI-DET-04 | Properties panel: status, severity, candidate root, blast radius (count + link), owners, associated plan and a "Timestamps & durations" section (opened, detected, proposed, resolved, MTTD, MTTR). |
| UI-DET-05 | Vertical timeline: time on the left, day separators, compressed gaps ("2 hours later…"), and the actor (person, agent or system) with a distinct icon. |

### 5.4 Live agent investigation

**References:** Browserbase agent run, LangSmith trace, StackAI run details, Vapi tool cards.

```
RCA agent · ● Running   7 steps · 38.2 s · 41.3k tokens · $0.07   Budget ███░░ 34%
▮▮ ▮ ▮▮▮ ▮ ▮                                             (mini timeline)
 ▸ Reason   Start from candidate root source.orders              0:02
 ▾ Tool     get_profile_history(raw.orders, customer_id, null_pct) 0:05
     Input  { "dataset": "raw.orders", ... }
     Output [ [118, 0.004], [119, 0.31] ]                       [Copy]
 ▸ Tool     run_sql_readonly                          ✓ verified 0:09
 ▸ Hypothesis  upstream_bug · source.orders · 0.82              0:31
 ◌ Running  search_knowledge("null customer_id")…
```

| ID | Rule |
|---|---|
| UI-AGT-01 | Header with agent, status, steps, duration, tokens, cost and a meter of the consumed run budget. |
| UI-AGT-02 | Each step is a row with a type badge (**Reason**, **Tool**, **Hypothesis**, **Error**), a one-line name or summary and relative time on the right. |
| UI-AGT-03 | Steps expand to show Input and Output as formatted JSON, with a copy button; long outputs are truncated with "Show more". |
| UI-AGT-04 | Evidence queries show their verification status (`verified` / `invalid`) on the same row. |
| UI-AGT-05 | The running step appears last with an activity indicator; new steps are appended without moving the scroll position if the user scrolled up ("Jump to latest" button). |
| UI-AGT-06 | PII values arrive masked from the backend and are shown as `•••` with a tooltip that explains why. |

### 5.5 Approvals

**References:** Graphite review, Hex notebook review, GitLab diff, Replit "Ready for review".

```
PLAN-7 · backfill · Risk HIGH · 1 of 2 approvals                       
┌ Summary ────────────────┐ ┌ Change ─────────────── [Unified|Split] ┐
│ Incident  INC-12        │ │ - select customer_id from raw.orders   │
│ Action    backfill      │ │ + select coalesce(customer_id, ...) ...│
│ Targets   staging.stg_… │ ├ Dry-run ───────────────────────────────┤
│ Rationale "..."         │ │ Rows affected  1,284                   │
│ Rollback  ▸ 2 statements│ │ null_pct       31.0% → 0.2%            │
└─────────────────────────┘ │ Checks         ✓ 6 passed · ✗ 0 failed │
                            └────────────────────────────────────────┘
┌ Your review ──────────────────────────────────────────────────────────┐
│ ☐ I reviewed the change, the dry-run and the rollback                 │
│ Comment (required to request changes) [                             ] │
│ ( ) Approve   ( ) Request changes                      [Submit review]│
└───────────────────────────────────────────────────────────────────────┘
```

| ID | Rule |
|---|---|
| UI-APR-01 | Review layout: plan summary on the left; change (SQL diff) and dry-run in the center; decision box pinned at the bottom. |
| UI-APR-02 | The diff supports unified and side-by-side views, with a "+n −m" count. |
| UI-APR-03 | The dry-run shows affected rows, each metric as "before → after" and passed/failed checks. If a check fails, approval is blocked. |
| UI-APR-04 | The decision is explicit: the user picks **Approve** or **Request changes** and confirms with **Submit review**. There is no one-click approval. |
| UI-APR-05 | For `high` risk, submitting requires ticking "I reviewed the change, the dry-run and the rollback". |
| UI-APR-06 | Approval progress is always visible ("1 of 2 approvals") along with who approved; a user who already approved sees their vote and cannot vote again. |
| UI-APR-07 | **Request changes** requires a comment; the comment then appears in the timeline and in the new investigation. |
| UI-APR-08 | Without `approver` permissions, the decision box is not shown; "Waiting for an approver" appears instead. |
| UI-APR-09 | There is no keyboard shortcut to approve: approval is always a deliberate click. |

### 5.6 Lineage explorer

**References:** incident.io catalog graph, Supabase schema visualizer, PlanetScale cluster. **Anti-pattern:** Profound citation graph.

| ID | Rule |
|---|---|
| UI-LIN-01 | **Left-to-right** DAG layout by layer (`source → raw → staging → marts`), computed with ELK; never force-directed. |
| UI-LIN-02 | Node = card with a layer icon, name in mono, a health dot and, if any, the ID of the open incident. At column level, the node expands into a table with its columns (Supabase style). |
| UI-LIN-03 | Floating controls panel at the top left: root node, depth, level (table / column), layer filter and "Expand a level deeper". |
| UI-LIN-04 | Zoom and "fit view" at the bottom left; minimap at the bottom right. Dotted background. |
| UI-LIN-05 | Selecting a node highlights its upstream and downstream and dims the rest; a right drawer shows detail, owners, latest profile and checks. |
| UI-LIN-06 | **Blast radius** mode colors the nodes affected by an incident and shows the count in the top bar. |
| UI-LIN-07 | There is always an alternative list view (upstream/downstream table) for accessibility and for large graphs. |

### 5.7 SQL assistant

**References:** Supabase SQL editor + assistant, Snowflake worksheet + CoCo, Databricks results, Stripe Sigma.

| ID | Rule |
|---|---|
| UI-SQL-01 | Split layout: conversation on the left (360 px) and editor + results on the right. |
| UI-SQL-02 | The generated query is **always** shown in the editor, editable and highlighted; SQL the user cannot see is never executed. |
| UI-SQL-03 | Next to the **Run** button the execution context is shown: `read-only` role and warehouse. |
| UI-SQL-04 | Results with **Table · Chart** tabs; headers with a type icon; footer with "n rows · x ms · ran Y ago"; a notice if the result was truncated by `LIMIT`. |
| UI-SQL-05 | If the guardrails reject the query, the reason appears inline above the editor (not in a toast) with the violated rule. |
| UI-SQL-06 | Fixed notice below the editor: "Generated by AI. Review the query before relying on the results." |

### 5.8 Rules

**References:** Vapi monitors, Databricks quality, Sentry cron monitors.

| ID | Rule |
|---|---|
| UI-RUL-01 | Table with: latest result status, `rule_id` (mono), dataset, type, severity, last observed value, last run and origin (`yaml`, `dbt`, `suggested`). |
| UI-RUL-02 | **Rules · Suggestions (n)** tabs; suggestions show the reason (for example, "0 nulls in 168 runs") and Accept / Dismiss buttons. |
| UI-RUL-03 | Editing happens in a drawer with a YAML editor; API validation errors are marked on the corresponding line. |
| UI-RUL-04 | A rule's detail shows the compiled SQL (read-only) and its result history in a chart. |

### 5.9 Simulator

| ID | Rule |
|---|---|
| UI-SIM-01 | Presented as a **demo panel**, with a banner that identifies it ("Simulation controls · affects only synthetic data"). |
| UI-SIM-02 | Each scenario is a card with title, category, target (`node_id`), status and an Activate / Deactivate switch. The ground truth is **not** shown (it would look like cheating in the demo). |
| UI-SIM-03 | Clock control: current tick, `+1`, `+6`, `+24` tick buttons and automatic speed. |
| UI-SIM-04 | Activating a scenario shows a toast with a "Watch detection →" link to the Overview. |

---

## 6. Components

Base: **shadcn/ui** in `apps/web/src/components/ui/`. Domain components in `apps/web/src/components/datapulse/`.

| Component | Base | Key variants / props | Usage rule |
|---|---|---|---|
| `StatusBadge` | Badge | `status` (incident, check or dataset status) | Icon + text, never color alone (UI-COL-04) |
| `SeverityBadge` | Badge | `severity` | 1–4 bars icon; solid background only for `critical` |
| `HealthDot` | — | `healthy \| warning \| critical \| unknown` | Always paired with text or a tooltip |
| `KpiCard` | Card | `label`, `value`, `delta`, `href`, `sparkline?` | At most 4 per row |
| `Sparkline` | Recharts | `data`, `anomalies?` | No axes; marks anomalies with a dot |
| `TimeSeriesChart` | Recharts | `series`, `expectedBand?`, `annotations?` | See §8 |
| `DataTable` | TanStack Table | sorting, selection, density, cursor pagination | Sticky header; clickable row |
| `FilterBar` | Popover + Command | chips, search, save view | State synced with the URL |
| `PropertiesPanel` | Card | collapsible sections | Detail pages only |
| `Timeline` | — | events grouped by day, gaps | Time on the left, actor with an icon |
| `AgentStep` | Collapsible | `type`, `title`, `duration`, `input`, `output`, `verified?` | See UI-AGT-02 to 04 |
| `HypothesisCard` | Card | `rootNode`, `category`, `confidence`, `evidence` | "Generated by agent" label |
| `ConfidenceMeter` | Progress | `value` 0..1 | Number + bar; < 0.5 in warning |
| `EvidenceItem` | — | `kind`, `summary`, `valid`, `citation?`, `query?` | Click opens the query or the citation |
| `CodeBlock` | CodeMirror (read-only) | `language` sql, json, yaml | Copy button; mono |
| `SqlEditor` | CodeMirror 6 | table and column autocompletion | See §5.7 |
| `DiffViewer` | `@codemirror/merge` | unified / split | "+n −m" count |
| `DryRunSummary` | Card | `rowsAffected`, `metricDiffs`, `checks` | "before → after" |
| `ApprovalBox` | Card + RadioGroup | `requiresApprovers`, `approvals`, `risk` | See UI-APR-04 to 09 |
| `LineageNode` | React Flow custom node | table / column level | See UI-LIN-02 |
| `CommandPalette` | cmdk | Actions / Recent / Pages / Incidents / Datasets groups | See §12 |
| `EmptyState` | — | `icon`, `title`, `description`, `action?` | See §7 |
| `Toast` | sonner | success / error / info | Brief confirmations only, never blocking errors |
| `ConfirmDialog` | AlertDialog | `destructive?` | For irreversible actions other than approving |

---

## 7. Interface states

Every view that loads data must design its states before it is considered done.

| State | Rule | Example |
|---|---|---|
| **Loading** (UI-STA-01) | Skeletons shaped like the final content; spinners only inside buttons. | Gray rows in the incidents table |
| **Empty** (UI-STA-02) | Icon, one line explaining why it is empty and, if applicable, an action. | "No incidents in the last 24 h. Activate a scenario in Simulator to see one." |
| **Insufficient data** (UI-STA-03) | On charts with fewer points than the warm-up: "Not enough data to display a trend (12 of 24 runs)". | Like Grok |
| **Error** (UI-STA-04) | Human message + the problem+json `code` + a Retry button; the error stays in the affected area, not the whole page. | "Couldn't load lineage (lineage_unavailable). Retry" |
| **Live / stale** (UI-STA-05) | "Live" indicator while SSE is active; "Updated 3 min ago" otherwise; a notice if the SSE connection drops. | Incident detail header |
| **No permission** (UI-STA-06) | Disallowed actions are **hidden**; if the user reaches a route without permission, the required role is explained. | Approvals for `viewer` |

---

## 8. Data visualization

| ID | Rule |
|---|---|
| UI-VIZ-01 | Time series → line; counts per tick → bars. No pie charts or 3D. |
| UI-VIZ-02 | At most 4 series per chart; more series are handled with a selector or small multiples. |
| UI-VIZ-03 | Monitored metrics show the **expected band** (shaded) and mark anomalies with a dot in the status color and a tooltip with score and threshold. |
| UI-VIZ-04 | Relevant events (incident start, plan execution) appear as annotated vertical lines. |
| UI-VIZ-05 | Units in the title or axis ("null rate (%)", "rows per tick"); the Y axis starts at 0 for counts. |
| UI-VIZ-06 | Categorical series colors are distinct from status colors so "series 2" is not confused with "warning". |
| UI-VIZ-07 | All charts use the global time range and share the time axis when they are on the same page. |
| UI-VIZ-08 | Selecting a bar or a range on a chart filters the related table (like Snowflake task runs). |

---

## 9. AI and agent UX

| ID | Rule |
|---|---|
| UI-AI-01 | All agent-generated content is identified with a **"Generated by agent"** label and the `Bot` icon. It is never presented as a system fact. |
| UI-AI-02 | Confidence is always shown as a number and a bar; below `min_confidence` the text says so: "Low confidence: escalated for human review". |
| UI-AI-03 | RAG citations are links with the document title; hovering shows the cited fragment. |
| UI-AI-04 | Cost, tokens and the model used are visible on every run (P3). |
| UI-AI-05 | Every agent output has quick feedback (useful / not useful) that is stored for evaluation. |
| UI-AI-06 | The agent never appears as a "character": no human avatar, no proper name; it is named by its function (Triage agent, RCA agent, SQL agent). |
| UI-AI-07 | When an agent is interrupted by its budget, the partial summary and what was left to investigate are shown, not a generic error. |

---

## 10. Content and microcopy

| ID | Rule |
|---|---|
| UI-TXT-01 | UI language: **English**, with all strings centralized for i18n (`next-intl`). See §15. |
| UI-TXT-02 | Sentence case in titles, buttons and menus ("Review plan", not "Review Plan"). |
| UI-TXT-03 | Buttons say what they do with a verb ("Approve plan", "Re-investigate"), never a bare "OK" or "Submit" outside forms. |
| UI-TXT-04 | Relative timestamps ("12 min ago") with the absolute date in a tooltip; UTC / local time selector in the user menu. |
| UI-TXT-05 | IDs and `node_id` always in mono, with a copy button on hover. |
| UI-TXT-06 | Numbers with thousands separators; percentages with one decimal; readable durations ("4 m 12 s"). |
| UI-TXT-07 | Errors say what happened and what to do: "The query touches schema `sim`, which agents can't read. Use `staging` or `marts`." |

---

## 11. Accessibility

Target: **WCAG 2.2 level AA**.

| ID | Rule |
|---|---|
| UI-A11Y-01 | Minimum contrast of 4.5:1 for text and 3:1 for icons and control borders, in both themes. |
| UI-A11Y-02 | Visible focus ring (indigo accent, 2 px) on every interactive element; never `outline: none` without a replacement. |
| UI-A11Y-03 | Everything is keyboard-operable, including the lineage graph (or its list view, UI-LIN-07). |
| UI-A11Y-04 | The timeline and live agent steps use `aria-live="polite"`; only completed steps are announced, not every token. |
| UI-A11Y-05 | `prefers-reduced-motion` is respected: no continuous loading animations or graph transitions. |
| UI-A11Y-06 | Tables with real semantics (`table`, `th`, `scope`); badges with accessible text; charts with an alternative text summary. |
| UI-A11Y-07 | Click targets are at least 24 × 24 px. |

---

## 12. Keyboard and shortcuts

| Shortcut | Action |
|---|---|
| `⌘K` / `Ctrl K` | Command palette: pages, incidents by ID, datasets, actions |
| `?` | Shortcut list |
| `g` `o` / `g` `i` / `g` `a` / `g` `l` / `g` `s` | Go to Overview / Incidents / Approvals / Lineage / SQL |
| `j` / `k` | Next / previous in lists |
| `Enter` | Open selected item |
| `/` | Focus search or filters |
| `[` | Collapse / expand sidebar |
| `⌘ Enter` | Run query in the SQL editor |
| `Esc` | Close drawer, popover or dialog |

| ID | Rule |
|---|---|
| UI-KEY-01 | The command palette groups results into Actions / Recent / Pages / Incidents / Datasets and shows the parent section in gray (like Vapi). |
| UI-KEY-02 | Each command shows its shortcut on the right to teach the keyboard (like Superhuman). |
| UI-KEY-03 | Approving, rejecting and activating scenarios have **no** shortcut (UI-APR-09). |

---

## 13. Implementation

| Topic | Decision |
|---|---|
| Tokens | CSS variables in `apps/web/src/app/globals.css` (shadcn tokens + `--status-*`), exposed in `tailwind.config` |
| Theme | `next-themes` with `class` on `<html>`; `system` by default |
| Fonts | `geist` via `next/font` |
| Icons | `lucide-react` |
| Tables | TanStack Table + an in-house `DataTable` component |
| Graphs | React Flow + `elkjs` for layout |
| Editor and diff | CodeMirror 6 (`@codemirror/lang-sql`, `@codemirror/merge`), lighter than Monaco |
| Charts | Recharts with a `TimeSeriesChart` wrapper |
| Command palette | `cmdk` (bundled with shadcn) |
| Toasts | `sonner` |
| Data | TanStack Query; SSE through a `useIncidentStream` hook that reconnects with `Last-Event-ID` |
| Visual catalog | Internal `/ui` route (development only) showing every component from §6 with its variants and states |

| ID | Rule |
|---|---|
| UI-IMP-01 | Literal colors, sizes or radii in components (`#hex`, `text-[13px]`) are forbidden; tokens only. A lint rule enforces it. |
| UI-IMP-02 | Components in `components/ui` contain no domain logic; components in `components/datapulse` do not fetch (they receive data through props). |
| UI-IMP-03 | Every domain component appears in `/ui` with all of its §7 states. |

---

## 14. UI review checklist

Copy into every pull request that touches `apps/web`:

- [ ] Uses tokens only; no literal colors or sizes (UI-IMP-01).
- [ ] Status communicated with icon + text, not color alone (UI-COL-04).
- [ ] Loading, empty, error, insufficient-data and no-permission states designed (§7).
- [ ] Filters, tabs and selection reflected in the URL (UI-LAY-09).
- [ ] Works with the keyboard and has visible focus (UI-A11Y-02, UI-A11Y-03).
- [ ] Reviewed in light and dark mode, and at 1024 px width.
- [ ] IDs and SQL in mono with copy (UI-TXT-05).
- [ ] Agent content labeled and with linked evidence (UI-AI-01, P5).
- [ ] New component added to `/ui`.

---

## 15. Open decisions

| Topic | Recommendation | Alternative |
|---|---|---|
| UI language | English, i18n-ready | Spanish first |
| Default theme | Follow the system | Dark by default (common in observability tools) |
| Accent color | Indigo | Another cool tone that does not clash with status colors |
| Visual prototype | Build `/ui` directly in code | Design the key screens first in Figma or a design canvas |

---

## Changelog

| Version | Date | Change |
|---|---|---|
| 0.2.0 | 2026-11-27 | Translated to English. |
| 0.1.0 | 2026-11-27 | Initial draft based on Mobbin references. |
