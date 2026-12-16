import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';
import { initializeAuthentication } from './api';
import './style.css';
import './workbench.css';

const client = new QueryClient({defaultOptions:{queries:{staleTime:10_000,retry:false,refetchOnWindowFocus:false}}});

async function start() {
  await initializeAuthentication();
  const container = document.getElementById('root');
  if (!container) throw new Error('Workbench mount node missing');
  createRoot(container).render(<QueryClientProvider client={client}><App/></QueryClientProvider>);
}
void start();
