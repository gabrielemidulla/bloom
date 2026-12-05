# Bloom mobile app

An Expo (React Native) app that pairs with a Bloom, lists your modules and
opens a module's UI in a WebView behind the host side of the `bloom/1` bridge.
It talks to core only through the client generated from
`apps/core/openapi.json` (`make api` at the root).

```sh
pnpm install
pnpm start        # then open it in Expo Go, or press a for an Android emulator
pnpm typecheck
pnpm lint         # pnpm fix repairs
```

## Pair with a local Bloom

The phone must reach core. From the Android emulator the host machine is
`10.0.2.2`, so with core on port 4100:

1. Start core with `BLOOM_PUBLIC_URL=http://10.0.2.2:4100`, or with your
   machine's LAN address for a physical phone.
2. In the dashboard open Settings, then Devices, and choose Pair a device.
3. In the app, scan the code, or choose "Enter manually" and type
   `10.0.2.2:4100` and the code.

A link pairs too, which is handy in an emulator without a camera. In Expo Go:

```sh
adb shell am start -a android.intent.action.VIEW \
  -d "exp://10.0.2.2:8081/--/pair?url=10.0.2.2:4100\&code=<code>"
```

In a build of the app the same link is `bloom://pair?url=...&code=...`, which
is what the dashboard's `/pair` page opens.

The app is outside the root pnpm workspace, with its own lockfile: Expo pins
its own React and toolchain. It links `@bloom/ui` for the bridge protocol only.

## Layout

| Path | What |
| --- | --- |
| `src/app` | Screens (expo-router): `pair`, `index` (home), `m/[id]`, `server` |
| `src/bridge` | The module host: WebView, bridge, native recorder |
| `src/data` | The API client's setup, queries, the paired server |
| `src/ui` | Design tokens and the few shared components |
| `src/api/generated` | Generated client. Never edit it. |

The tokens in `src/ui/theme.ts` mirror `packages/ui/src/tokens.css`; change
them together. Text is set in Inter, code in Geist Mono.
