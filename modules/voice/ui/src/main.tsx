import {BloomProvider} from '@bloom/ui/react';
import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';

import {App} from './App';
import './index.css';

createRoot(document.getElementById('root') as HTMLElement).render(
  <StrictMode>
    <BloomProvider>
      <App />
    </BloomProvider>
  </StrictMode>,
);
