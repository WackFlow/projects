import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, HashRouter } from "react-router-dom";
import { App } from "./App";
import "./theme.css";
import "./styles.css";

const root = document.getElementById("root");
if (!root) {
  throw new Error("Корневой элемент #root не найден");
}
const Router = import.meta.env.MODE === "space" ? HashRouter : BrowserRouter;
createRoot(root).render(
  <StrictMode>
    <Router>
      <App />
    </Router>
  </StrictMode>,
);
