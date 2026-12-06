/**
 * The Lab: the person's workflows at `/`, one open on the canvas at
 * `/w/<id>`.
 */

import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {useEffect, useState} from 'react';

import {listNodeTypes, type NodeType} from './api';
import {client} from './api/client.gen';
import {Editor} from './editor';
import {Home} from './home';

export function App() {
  const bloom = useBloom();
  useApi(client);
  const open = /^\/w\/(\w+)$/.exec(useRoute())?.[1];
  const [types, setTypes] = useState<NodeType[]>();

  useEffect(() => {
    listNodeTypes().then(setTypes, () =>
      bloom.toast('Could not load the Lab. Try again.', 'error'),
    );
  }, [bloom]);

  if (!open) return <Home />;
  if (!types) return null;
  return <Editor key={open} id={open} types={types} />;
}
