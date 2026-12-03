# NutriSafe AI Project Plan

## ✅ Completed
- Stale SIMULATION labels fixed
- GitHub Pages demo site created and pushed
- Python test suite passes
- JavaScript syntax checks pass
- Backend emergency/webhook code inspected
- All CSS files read (tokens.css, base.css, components.css, app.css, fonts.css, animations.css)
- All JS files read (app.js, home.js, responder.js, ui.js, api.js, charts.js, landing.js, image-utils.js)
- All template files read (dashboard.html, index.html, responder.html)

## 🔄 Active Tasks
### 1. UI Redesign to Premium Healthcare Aesthetic
- **Dashboard** (templates/dashboard.html): Apply premium healthcare aesthetic using existing tokens
- **Index** (templates/index.html): Apply premium healthcare aesthetic using existing tokens  
- **Responder** (templates/responder.html): Apply premium healthcare aesthetic using existing tokens
- **Color Scheme**: Use --navy, --midnight, --blue, --indigo, --lavender palette
- **Glass Cards**: Use backdrop-filter with var(--surface) transparency
- **Typography**: Use Plus Jakarta Sans (already configured)

### 2. GPS/Location Sharing Implementation
- **User Action Trigger**: Require explicit button click to start location tracking
- **Permission Handling**: Show clear prompt when permission denied
- **Timeout**: 15-second timeout for location acquisition
- **Accuracy Indicator**: Show GPS accuracy ring with pulse animation
- **Location Sharing**: Send coordinates to backend via webhook when SOS is activated

### 3. Emergency SOS Workflow Enhancement
- **Clear Activation**: SOS button with pulse animation when active
- **Explicit Cancellation**: Clear "Cancel" button that resets all states
- **112 Dialer**: Open tel:112 via explicit user confirmation (window.confirm)
- **Webhook Notifications**: Send real contact info to configured webhook
- **SOS State Tracking**: Update UI with location, facility, and alert status

### 4. Animation System
- **Gradient Backgrounds**: Apply mesh-bg to body or app-shell
- **Floating Particles**: Add subtle particle effects for depth
- **Heartbeat Visualizations**: ECG-style pulse animations for health metrics
- **Entrance Transitions**: Smooth card and modal entrance animations
- **SOS Indicators**: GPS ring and SOS button pulse animations
- **Reduced Motion**: All animations respect prefers-reduced-motion media query

## 📂 Files to Modify
1. **templates/dashboard.html** - Add animations.css link, update SOS button class
2. **templates/index.html** - Add animations.css link, apply premium aesthetic
3. **templates/responder.html** - Add animations.css link, update SOS button class
4. **static/js/app.js** - Update updateSosContext(), add GPS accuracy/timestamp display
5. **static/js/home.js** - Enhance locate facilities with GPS ring animation
6. **static/css/animations.css** - Verify SOS pulse animation exists (already present)

## 🛑 Blocked Items
- Manual mobile testing impossible (no browser)
- GitHub Pages not live (needs GitHub.com configuration)
- Must rely on automated tests and code review

## ✅ Next Steps
1. Implement UI redesign with premium healthcare aesthetic
2. Add GPS/location sharing with user action trigger
3. Enhance emergency SOS with pulse animation and explicit actions
4. Add animations.css to all templates
5. Run full test suite
6. Configure GitHub Pages on GitHub.com