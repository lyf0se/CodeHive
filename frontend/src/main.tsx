import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { Toaster } from "sonner";

import App from "@/app/App";
import { PresentationSync } from "@/components/layout/PresentationSync";
import { ThemeSync } from "@/components/layout/ThemeSync";
import { TypeScaleSync } from "@/components/layout/TypeScaleSync";
import { useThemeStore } from "@/store/theme";
import "@/styles/index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
      staleTime: 4_000,
    },
  },
});

function ThemedToaster() {
  const resolved = useThemeStore((state) => state.resolved);

  return (
    <Toaster
      theme={resolved}
      position="bottom-right"
      toastOptions={{
        style: {
          background: "var(--color-ink-850)",
          border: "1px solid var(--color-line)",
          color: "var(--text)",
        },
      }}
    />
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ThemeSync />
        <PresentationSync />
        <TypeScaleSync />
        <App />
        <ThemedToaster />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
