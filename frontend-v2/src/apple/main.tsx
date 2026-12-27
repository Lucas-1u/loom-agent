import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./apple.css";
import "../styles/prose.css";
import { AppleApp } from "./AppleApp";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppleApp />
  </StrictMode>,
);
