/* feature/main.js — split from app.js */
"use strict";

tickClock(); clockTimer = setInterval(tickClock, 1000);
startDashEvents();
route();
setInterval(() => { if (!sseAlive && !pollTimer) setConn("err"); }, 30000);
