# Working on Bloom

Bloom is a product we tend, not a prototype. Read `ARCHITECTURE.md` first: it
is the contract between the parts. Leave every file you touch a little cleaner
than you found it, and prefer deleting code to adding it.

## Rules

- **Minimal.** No speculative options, layers or abstractions. Three similar
  lines beat a premature helper. If a feature is not in `ARCHITECTURE.md`,
  change the architecture first, in the same change.
- **Python follows the Google Python Style Guide**
  (https://google.github.io/styleguide/pyguide.html): 80 columns, Google
  docstrings, `import module` rather than `from module import name` (except
  `typing` and `collections.abc`). Run `uv run ruff check . && uv run ruff
  format .` in the project you changed; the config enforces part of the guide.
  Type-annotate everything public.
- **TypeScript follows the Google TypeScript Style Guide**
  (https://google.github.io/styleguide/tsguide.html), enforced by `gts`
  (`pnpm lint`, `pnpm fix`). Named exports only, no `any`, no default exports
  except where a framework requires them (route modules).
- **pnpm, never npm or npx. uv, never pip.**
- **OpenAPI is the only API contract.** Endpoint function name = operation id.
  After changing an endpoint or schema run `make api`; commit the exported
  schema and the generated client; never edit either by hand. Never write a
  `fetch` to core by hand in the dashboard.
- **Database**: after changing a model, `uv run alembic revision --autogenerate
  -m "<what changed>"` in `apps/core`, then read the migration.
- **Modules never load models**, never import from `apps/`, and only use
  `bloom-sdk`. First-party modules get no private doors.
- **Errors are for people.** Say what happened and what to do next. API errors
  are problem documents with a stable `code`.
- **Tests**: every endpoint and every scheduler/resolution rule has a test.
  `make ci` runs what CI runs; run it before you say you are done.
- **Both modes.** Every UI change is looked at and screenshotted in Simple and
  in Advanced (light and dark, desktop and phone, wherever the two differ).
  The e2e suite runs as two projects, `simple` and `advanced`, each with its
  own fixture user; a test for an advanced-only control also asserts, in
  `simple`, that the control is absent from the page: absent, never disabled
  or hidden with CSS. Mark advanced-only UI with `<Advanced>` from `@bloom/ui`
  and nothing else. The mode only changes what is shown: every action it
  reveals has its own permission check and a test that the endpoint refuses
  a Simple user without that permission exactly as it refuses an Advanced one.
- **UI**: look at what you build. Take a screenshot in light and dark, at
  desktop and phone width, and fix what is off before calling it finished.
  Use the design tokens; never hard-code a colour, radius or duration.
- **Docs**: a change to a manifest field, SDK function, endpoint or command
  updates `apps/docs` in the same change.
- **Comments** explain why, not what. No comments that narrate the change.
- Secrets live in `.env` (gitignored). Never commit one.

## Map

| Path | What | Stack |
| --- | --- | --- |
| `apps/core` | API, auth, module supervisor, gateway | FastAPI, SQLAlchemy, Alembic, uv |
| `apps/models` | Model manager | FastAPI, uv |
| `apps/web` | Dashboard | React Router, Tailwind v4, shadcn/ui, pnpm |
| `apps/docs` | Documentation | Fumadocs, pnpm |
| `packages/sdk-py` | `bloom-sdk` for module backends | Python |
| `packages/ui` | `@bloom/ui`: design system, bridge and build for module UIs | TypeScript, React |
| `modules/` | First-party modules | bloom-sdk |
| `catalog/` | Model catalog | YAML |

## Design language

Monochrome: black, white and greys; colour only for state (destructive,
success), inside art, in other products' logos, and for data types and
the positive/negative prompt on the Lab's canvas (the `socket-*` and
`node-*` tokens). Art is `Art` from
`@bloom/ui`: soft blurred colour with film grain, one scene per first-party
surface, a cover seeded by id for the rest. Inter for text, Geist Mono for
code. Large radii, pill buttons, generous padding, one clear action per view.
Transitions are short (150–250 ms), ease-out, and only on opacity, transform
and colour. Light and dark are equals.
