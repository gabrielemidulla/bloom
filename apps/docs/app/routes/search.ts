import {createFromSource} from 'fumadocs-core/search/server';

import {source} from '~/lib/source';

// A static search index, written at build time; the search dialog loads it once.
const server = createFromSource(source, {language: 'english'});

export async function loader() {
  return server.staticGET();
}
