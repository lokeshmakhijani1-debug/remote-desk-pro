import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import BrowserHostSimulator from "./BrowserHostSimulator";
import "./styles.css";
import "./BrowserHostSimulator.css";
const isBrowserHostSimulator=window.location.pathname.replace(/\\/$/,"")==="/host-simulator";
ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode>{isBrowserHostSimulator?<BrowserHostSimulator/>:<App/>}</React.StrictMode>);
if(import.meta.env.PROD&&"serviceWorker" in navigator){window.addEventListener("load",()=>{void navigator.serviceWorker.register("/sw.js").catch(error=>console.warn("PWA service worker registration failed",error));});}
