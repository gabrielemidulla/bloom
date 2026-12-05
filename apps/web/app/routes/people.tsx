import {MailIcon, ShieldIcon, UserPlusIcon, UsersIcon} from 'lucide-react';
import {useState} from 'react';
import {Navigate, useSearchParams} from 'react-router';

import {Button, Tabs, TabsContent, TabsList, TabsTrigger} from '@bloom/ui';
import {InvitationList, InviteDialog} from '~/components/people/invitations';
import {PeopleList} from '~/components/people/people-list';
import {RolesEditor} from '~/components/people/roles-editor';
import {TopBarActions, useCrumbs} from '~/components/shell/crumbs';
import {useCan, useInvitations} from '~/data/queries';

const TABS = ['people', 'roles', 'invitations'] as const;
type Tab = (typeof TABS)[number];

export default function People() {
  useCrumbs({label: 'People'});
  const allowed = useCan('users:manage');
  const [params, setParams] = useSearchParams();
  const [inviting, setInviting] = useState(false);
  const open = useInvitations().data?.length ?? 0;
  if (!allowed) return <Navigate to="/" replace />;
  const asked = params.get('tab') as Tab | null;
  const tab: Tab = asked && TABS.includes(asked) ? asked : 'people';

  return (
    <div className="mx-auto w-full max-w-5xl px-(--space-page) pt-4 pb-(--space-section)">
      <TopBarActions>
        <Button size="sm" onClick={() => setInviting(true)}>
          <UserPlusIcon />
          Invite
        </Button>
      </TopBarActions>
      <Tabs
        value={tab}
        onValueChange={next =>
          setParams(next === 'people' ? {} : {tab: next}, {replace: true})
        }
      >
        <TabsList>
          <TabsTrigger value="people">
            <UsersIcon />
            People
          </TabsTrigger>
          <TabsTrigger value="roles">
            <ShieldIcon />
            Roles
          </TabsTrigger>
          <TabsTrigger value="invitations">
            <MailIcon />
            Invitations
            {open > 0 && (
              <span className="rounded-full bg-muted px-1.5 text-xs tabular-nums">
                {open}
              </span>
            )}
          </TabsTrigger>
        </TabsList>
        <TabsContent value="people" className="mt-6">
          <PeopleList />
        </TabsContent>
        <TabsContent value="roles" className="mt-6">
          <RolesEditor />
        </TabsContent>
        <TabsContent value="invitations" className="mt-6">
          <InvitationList onInvite={() => setInviting(true)} />
        </TabsContent>
      </Tabs>
      <InviteDialog open={inviting} onOpenChange={setInviting} />
    </div>
  );
}
