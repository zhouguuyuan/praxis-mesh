import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';
import './style.css';

const client = new QueryClient({defaultOptions:{queries:{staleTime:10_000,retry:false,refetchOnWindowFocus:false}}});
const container = document.getElementById('root');
if (!container) throw new Error('缺少工作台挂载节点');
createRoot(container).render(<StrictMode><QueryClientProvider client={client}><App/></QueryClientProvider></StrictMode>);
