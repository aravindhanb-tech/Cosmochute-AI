import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "@tanstack/react-router";
import { CosmoProvider } from "./lib/store";
import { router } from "./router";
import { applyTheme, savedTheme } from "./lib/theme";
import "./styles.css";

applyTheme(savedTheme()); // before the first paint, so there is no flash of the other theme

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <CosmoProvider>
      <RouterProvider router={router} />
    </CosmoProvider>
  </StrictMode>,
);
