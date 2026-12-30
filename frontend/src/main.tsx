import "@fontsource-variable/public-sans/index.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { App } from "./app/App";
import { SessionGate } from "./app/session";
import { ToastHost } from "./components/ui";
import "./styles.css";

const client = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000, refetchOnWindowFocus: true } } });
createRoot(document.getElementById("root")!).render(<QueryClientProvider client={client}><BrowserRouter><ToastHost><SessionGate><App /></SessionGate></ToastHost></BrowserRouter></QueryClientProvider>);
