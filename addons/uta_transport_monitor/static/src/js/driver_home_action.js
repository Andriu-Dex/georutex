/** @odoo-module **/

import { registry } from "@web/core/registry";
import { Component, onMounted, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import {
    captureGeorutexFlip,
    playGeorutexFlip,
} from "./georutex_motion";

class QuickJustificationDialog extends Component {
    static template = "uta_transport_monitor.QuickJustificationDialog";
    static components = { Dialog };
    static props = ["close", "incident", "categories", "onSubmitted"];

    setup() {
        this.orm = useService("orm");
        this.state = useState({ category: "", notes: "", saving: false, error: "" });
    }

    get canSubmit() {
        return this.state.category && !this.state.saving
            && (this.state.category !== "other" || this.state.notes.trim());
    }

    selectCategory(category) {
        this.state.category = category;
    }

    async submit() {
        if (!this.canSubmit) return;
        this.state.saving = true;
        this.state.error = "";
        try {
            await this.orm.call("transport.incident", "submit_quick_justification", [
                [this.props.incident.id], this.state.category, this.state.notes,
            ]);
        } catch (error) {
            this.state.error = error.exceptionName === "odoo.exceptions.UserError"
                ? error.data.message : "No se pudo enviar la justificación.";
            this.state.saving = false;
            return;
        }
        this.props.onSubmitted();
        this.props.close();
    }
}

export class GeoRutexDriverHomeAction extends Component {
    static template = "uta_transport_monitor.GeoRutexDriverHomeAction";

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        this.notification = useService("notification");
        this.userService = useService("user");
        this.drawer = useService("georutex_drawer");
        this.dialog = useService("dialog");

        this.mapRef = useRef("driverMapCanvas");
        this.tripsListRef = useRef("driverTripsList");

        this._map = null;
        this._layerGroup = null;
        this._stopMarkers = new Map();
        this._refreshTimer = null;
        this._hasFittedMap = false;
        this._polling = false;
        this._lastRefresh = performance.now();
        this._requestId = 0;

        this._onWindowResize = () => {
            if (this._map) {
                this._map.invalidateSize({ pan: false });
            }
        };

        this.state = useState({
            isLoading: true,
            isTransitioning: false,
            error: "",
            driverName: "",
            driverEmail: "",
            localDateLabel: "",
            localTimeLabel: "",
            tripFilter: "all",
            selectedStopId: null,
            stats: {
                total_trips: 0,
                active_trips: 0,
                completed_trips: 0,
                pending_incidents: 0,
                total_incidents: 0,
            },
            featuredTrip: null,
            hero: { mode: "none", today: [], pending_justifications: { count: 0, items: [] } },
            categories: [],
            clock: performance.now(),
            detailsOpen: false,
            vehicles: [],
            trips: [],
            incidents: [],
        });

        onMounted(() => {
            void this.loadDriverHome();
            window.addEventListener("resize", this._onWindowResize);
            this._refreshTimer = window.setInterval(() => void this.tick(), 1000);
        });
        useEffect(
            () => this._ensureMapAndRender(),
            () => [this.mapRef.el, this.state.featuredTrip],
        );

        onWillUnmount(() => {
            this._requestId++;
            window.removeEventListener("resize", this._onWindowResize);
            if (this._refreshTimer) {
                window.clearInterval(this._refreshTimer);
                this._refreshTimer = null;
            }
            if (this._map) {
                this._map.remove();
                this._map = null;
                this._layerGroup = null;
                this._stopMarkers.clear();
            }
        });
    }

    async tick() {
        const now = performance.now();
        if (this.state.hero.mode === "next") this.state.clock = now;
        const active = this.state.hero.mode === "in_progress";
        if (this._polling || this.state.isLoading || this.state.isTransitioning
            || now - this._lastRefresh < (active ? 5000 : 30000)) return;

        this._polling = true;
        this._lastRefresh = now;
        const requestId = this._requestId;
        try {
            if (active) {
                try {
                    await this.orm.silent.call("transport.trip", "action_live_refresh", [
                        [this.state.hero.trip.id],
                    ]);
                } catch {
                    console.warn("GeoRutex live refresh failed. Reloading stored trip data.");
                }
            }
            if (this._refreshTimer && requestId === this._requestId && !this.state.isTransitioning) {
                await this.loadDriverHome(false, true);
            }
        } finally {
            this._polling = false;
        }
    }

    get countdown() {
        const seconds = this.state.hero.trip.starts_in_s
            - Math.floor((this.state.clock - this._countdownOrigin) / 1000);
        if (seconds === 0) return "ahora";
        const remaining = Math.abs(seconds);
        const hours = Math.floor(remaining / 3600);
        const minutes = Math.floor((remaining % 3600) / 60);
        const duration = hours ? `${hours} h ${minutes} min`
            : minutes ? `${minutes} min` : `${remaining} s`;
        return seconds > 0 ? `en ${duration}` : `hace ${duration}`;
    }

    openQuickJustification(incident) {
        this.dialog.add(QuickJustificationDialog, {
            incident,
            categories: this.state.categories,
            onSubmitted: () => {
                this.notification.add("Justificación enviada.", { type: "success" });
                void this.loadDriverHome();
            },
        });
    }

    toggleDetails() {
        this.state.detailsOpen = !this.state.detailsOpen;
    }

    get primaryVehicle() {
        return this.state.vehicles.length ? this.state.vehicles[0] : null;
    }

    get hasAnyTrips() {
        return Boolean(this.state.featuredTrip) || (this.state.trips && this.state.trips.length > 0);
    }

    get gpsStatusInfo() {
        const v = this.primaryVehicle;
        if (!v) {
            return { label: "Sin unidad vinculada", dot: "is-muted", tone: "is-muted", lastFix: "Sin registro" };
        }
        if (v.freshness === "online" || v.freshness === "fresh") {
            return { label: "GPS en línea", dot: "is-green is-pulse", tone: "is-green", lastFix: v.last_gps_time_local };
        }
        if (v.freshness === "stale") {
            return { label: "Señal reciente", dot: "is-amber", tone: "is-amber", lastFix: v.last_gps_time_local };
        }
        return { label: "Sin señal GPS", dot: "is-red", tone: "is-red", lastFix: v.last_gps_time_local };
    }

    get currentSpeedDisplay() {
        if (this.state.featuredTrip && this.state.featuredTrip.vehicle_speed_display && this.state.featuredTrip.vehicle_speed_display !== "N/A") {
            return this.state.featuredTrip.vehicle_speed_display;
        }
        const v = this.primaryVehicle;
        if (v && v.has_speed && (v.freshness === "online" || v.freshness === "fresh")) {
            return `${v.speed} km/h`;
        }
        return "Sin datos";
    }

    setTripFilter(nextFilter) {
        const rows = this.tripsListRef.el
            ? this.tripsListRef.el.querySelectorAll(".grx-ledger-row")
            : null;
        const flipState = captureGeorutexFlip(rows);
        this.state.tripFilter = nextFilter;
        if (flipState) {
            window.requestAnimationFrame(() => playGeorutexFlip(flipState, { duration: 0.24 }));
        }
    }

    get filteredTrips() {
        const list = this.state.trips || [];
        if (this.state.tripFilter === "active") {
            return list.filter((t) => t.state === "in_progress" || t.state === "scheduled");
        }
        if (this.state.tripFilter === "completed") {
            return list.filter((t) => t.state === "completed");
        }
        return list;
    }

    get hasMapPoints() {
        const ft = this.state.featuredTrip;
        const v = this.primaryVehicle;
        const hasStops = Boolean(ft && (ft.stops || []).some((s) => s.has_coords));
        const hasVeh = Boolean((ft && ft.vehicle_has_coords) || (v && v.has_coordinates));
        return hasStops || hasVeh;
    }

    _ensureMapAndRender() {
        if (!this.mapRef.el || typeof window.L === "undefined") {
            if (this._map) {
                this._map.remove();
                this._map = null;
                this._layerGroup = null;
                this._hasFittedMap = false;
                this._stopMarkers.clear();
            }
            return;
        }
        if (!this._map) {
            this._map = window.L.map(this.mapRef.el, {
                zoomControl: true,
                attributionControl: true,
                scrollWheelZoom: false,
            }).setView([-1.249, -78.625], 13);

            window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
                maxZoom: 19,
                attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
            }).addTo(this._map);

            this._layerGroup = window.L.layerGroup().addTo(this._map);
        }
        this._renderMap();
    }

    _renderMap() {
        if (!this._map || !this._layerGroup || typeof window.L === "undefined") return;
        this._layerGroup.clearLayers();
        this._stopMarkers.clear();

        const boundsPts = [];
        const ft = this.state.featuredTrip;

        if (ft && Array.isArray(ft.reference_polyline) && ft.reference_polyline.length >= 2) {
            window.L.polyline(ft.reference_polyline, {
                color: "#1a56db",
                weight: 4,
                opacity: 0.85,
            }).addTo(this._layerGroup);
            ft.reference_polyline.forEach((pt) => boundsPts.push(pt));
        }

        if (ft && Array.isArray(ft.stops)) {
            ft.stops.forEach((st) => {
                if (!st.has_coords) return;
                const lat = Number(st.latitude);
                const lon = Number(st.longitude);
                if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
                const bg = st.visited
                    ? "#15803d"
                    : st.order === ft.next_stop_order
                    ? "#1a56db"
                    : "#64748b";
                const icon = window.L.divIcon({
                    className: "custom-div-icon",
                    html: `<div class="georutex-stop-marker" style="background:${bg};">${st.order}</div>`,
                    iconSize: [28, 28],
                    iconAnchor: [14, 14],
                });
                const marker = window.L.marker([lat, lon], { icon }).addTo(this._layerGroup);
                marker.bindPopup(
                    `<strong>${st.order}. ${st.name}</strong><br/>` +
                    `<span>${st.visited ? `Visitada (${st.arrival_local || "OK"})` : "Pendiente de paso"}</span>`
                );
                this._stopMarkers.set(st.id, marker);
                boundsPts.push([lat, lon]);
            });
        }

        const vehLat = ft && ft.vehicle_has_coords ? Number(ft.vehicle_lat) : (this.primaryVehicle && this.primaryVehicle.has_coordinates ? Number(this.primaryVehicle.latitude) : null);
        const vehLon = ft && ft.vehicle_has_coords ? Number(ft.vehicle_lon) : (this.primaryVehicle && this.primaryVehicle.has_coordinates ? Number(this.primaryVehicle.longitude) : null);
        if (vehLat !== null && vehLon !== null && Number.isFinite(vehLat) && Number.isFinite(vehLon)) {
            const busIcon = window.L.divIcon({
                className: "custom-div-icon",
                html: '<div class="georutex-live-bus-marker fresh"><div class="georutex-pulse-ring"></div><i class="fa fa-bus"></i></div>',
                iconSize: [36, 36],
                iconAnchor: [18, 18],
            });
            const m = window.L.marker([vehLat, vehLon], { icon: busIcon }).addTo(this._layerGroup);
            const vName = (this.primaryVehicle && this.primaryVehicle.name) || (ft && ft.vehicle_name) || "Mi Unidad";
            m.bindPopup(`<strong>${vName}</strong><br/><span>Velocidad: ${this.currentSpeedDisplay}</span>`);
            boundsPts.push([vehLat, vehLon]);
        }

        if (boundsPts.length && !this._hasFittedMap) {
            this._map.fitBounds(window.L.latLngBounds(boundsPts), { padding: [32, 32], maxZoom: 15 });
            this._hasFittedMap = true;
        }
    }

    focusStop(stop) {
        this.state.selectedStopId = stop.id;
        if (!this._map || !stop.has_coords) return;
        this._map.flyTo([Number(stop.latitude), Number(stop.longitude)], 16, { duration: 0.65 });
        const marker = this._stopMarkers.get(stop.id);
        if (marker) marker.openPopup();
    }

    recenterMap() {
        this._hasFittedMap = false;
        this._renderMap();
    }

    async loadDriverHome(showNotice = false, silent = false) {
        const requestId = ++this._requestId;
        if (!silent) {
            this.state.isLoading = true;
            this.state.error = "";
        }
        try {
            const orm = silent ? this.orm.silent : this.orm;
            const payload = await orm.call(
                "transport.trip",
                "get_driver_home_data",
                []
            );
            if (requestId !== this._requestId) return;
            this._countdownOrigin = performance.now();
            this.state.clock = this._countdownOrigin;
            if (payload.hero.mode !== this.state.hero.mode) {
                this._lastRefresh = this._countdownOrigin;
            }
            this.state.hero = payload.hero;
            this.state.categories = payload.justification_categories;
            this.state.driverName = payload.driver_name || "Conductor";
            this.state.driverEmail = payload.driver_email || "";
            this.state.localDateLabel = payload.local_date_label || "";
            this.state.localTimeLabel = payload.local_time_label || "";
            this.state.stats = payload.stats || this.state.stats;
            if (this.state.featuredTrip?.id !== payload.featured_trip?.id) {
                this._hasFittedMap = false;
            }
            this.state.featuredTrip = payload.featured_trip || null;
            this.state.vehicles = payload.vehicles || [];
            this.state.trips = payload.trips || [];
            this.state.incidents = payload.incidents || [];
            this.state.error = "";

            if (showNotice) {
                this.notification.add("Jornada operativa actualizada.", {
                    type: "info",
                    sticky: false,
                });
            }
        } catch (err) {
            if (requestId !== this._requestId) return;
            console.error("GeoRutexDriverHome load error:", err);
            const msg = String((err && err.message) || "");
            if (msg.toLowerCase().includes("session") || (err && err.name === "SessionExpiredError")) {
                window.location.href = "/georutex/acceso";
                return;
            }
            if (!silent) {
                this.state.error =
                    "No se pudo conectar con el servidor para cargar tu jornada. Reintenta en unos segundos.";
            }
        } finally {
            if (!silent && requestId === this._requestId) {
                this.state.isLoading = false;
            }
        }
    }

    async transitionTrip(tripId, targetAction) {
        if (this.state.isTransitioning) return;
        if (targetAction === "complete") {
            const ok = window.confirm(
                "¿Confirmas que deseas finalizar este recorrido? Esta acción registrará la hora de cierre."
            );
            if (!ok) return;
        }
        this.state.isTransitioning = true;
        try {
            const result = await this.orm.call(
                "transport.trip",
                "action_driver_transition_trip",
                [tripId, targetAction]
            );
            this.notification.add(
                targetAction === "start"
                    ? "Recorrido iniciado correctamente."
                    : "Recorrido finalizado correctamente.",
                { type: "success", sticky: false }
            );
            await this.loadDriverHome(false);
            if (result.action) {
                await this.actionService.doAction(result.action);
            }
        } catch (err) {
            console.error("GeoRutexDriverHome transition error:", err);
            this.notification.add(
                "No se pudo cambiar el estado del recorrido.",
                { type: "danger", sticky: false }
            );
        } finally {
            this.state.isTransitioning = false;
        }
    }

    async openProfile() {
        try {
            await this.drawer.openPreferences(this.userService.userId);
        } catch (err) {
            console.error("Error opening driver profile:", err);
        }
    }

    openNewIncident(tripId = false) {
        if (!this.hasAnyTrips) {
            this.notification.add(
                "Necesitas al menos un recorrido asignado para reportar una incidencia.",
                { type: "warning", sticky: false }
            );
            return;
        }
        const context = { default_source: "manual" };
        if (tripId) context.default_trip_id = tripId;
        this.drawer.openRecord({
            resModel: "transport.incident",
            title: "Reportar incidencia",
            subtitle: "Registra la novedad de tu recorrido; el equipo de operación la revisará.",
            eyebrow: "Operación en ruta",
            context,
            width: 560,
            allowOpenFull: false,
            saveNotice: "Incidencia registrada correctamente.",
            onRecordSaved: async () => {
                await this.loadDriverHome(false);
            },
        });
    }

    openAllIncidents() {
        this.actionService.doAction("uta_transport_monitor.action_transport_incident");
    }

    openIncidentDetail(incidentId) {
        this.drawer.openRecord({
            resModel: "transport.incident",
            resId: incidentId,
            title: "Detalle de incidencia",
            subtitle: "Consulta el estado, evidencia o envía una justificación.",
            eyebrow: "Mis incidencias",
            width: 560,
            allowOpenFull: true,
            saveNotice: "Incidencia actualizada.",
            onRecordSaved: async () => {
                await this.loadDriverHome(false);
            },
        });
    }

    openMyTrips() {
        this.actionService.doAction("uta_transport_monitor.action_transport_trip_my_driver");
    }

    openTripDetail(tripId) {
        this.actionService.doAction({
            type: "ir.actions.act_window",
            name: "Detalle del Recorrido",
            res_model: "transport.trip",
            res_id: tripId,
            views: [[false, "form"]],
            view_mode: "form",
            target: "current",
        });
    }

    openLiveMap() {
        this.actionService.doAction("uta_transport_monitor.action_transport_live_fleet_map");
    }

    getStateBadgeClass(stateCode) {
        const map = {
            draft: "is-muted",
            scheduled: "is-blue",
            in_progress: "is-amber",
            completed: "is-green",
            cancelled: "is-muted",
        };
        return map[stateCode] || "is-muted";
    }

    getSeverityBadgeClass(sev) {
        const map = {
            critical: "is-red",
            high: "is-red",
            medium: "is-amber",
            low: "is-blue",
        };
        return map[sev] || "is-muted";
    }
}

registry
    .category("actions")
    .add("uta_transport_driver_home", GeoRutexDriverHomeAction);
