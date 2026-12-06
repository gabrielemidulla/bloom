import {index, layout, route, type RouteConfig} from '@react-router/dev/routes';

// The kitchen sink is for building Bloom, not for using it.
const devRoutes =
  process.env.NODE_ENV === 'production'
    ? []
    : [route('design', 'routes/design.tsx')];

export default [
  layout('routes/auth-layout.tsx', [
    route('setup', 'routes/setup.tsx'),
    route('login', 'routes/login.tsx'),
    route('invite/:token', 'routes/invite.tsx'),
  ]),
  layout('routes/app-layout.tsx', [
    index('routes/home.tsx'),
    route('modules', 'routes/modules.tsx'),
    route('modules/:id', 'routes/module-detail.tsx'),
    route('m/:id/*', 'routes/module-host.tsx'),
    route('models', 'routes/models.tsx'),
    route('models/providers/:id', 'routes/provider.tsx'),
    route('connectors', 'routes/connectors.tsx'),
    route('connectors/:id', 'routes/connector.tsx'),
    route('people', 'routes/people.tsx'),
    route('activity', 'routes/activity.tsx'),
    route('settings', 'routes/settings.tsx'),
    route('*', 'routes/not-found.tsx'),
  ]),
  // Opened from a pairing link, signed in or not.
  route('pair', 'routes/pair.tsx'),
  ...devRoutes,
] satisfies RouteConfig;
