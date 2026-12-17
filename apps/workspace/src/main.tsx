import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "@tanstack/react-router";
import { CosmoProvider } from "./lib/store";
import { router } from "./router";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <CosmoProvider>
      <RouterProvider router={router} />
    </CosmoProvider>
  </StrictMode>,
);
