/** @odoo-module **/

import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component, onMounted, onWillUnmount, useRef, useEffect, useState } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

export class TripMapWidget extends Component {
    static template = "uta_transport_monitor.TripMapWidget";
    static props = {
        ...standardFieldProps,
    };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.mapRef = useRef("mapContainer");
        this.map = null;
        this.resizeObserver = null;
        this.mapRequest = 0;
        this.layers = {
            reference: null,
            stops: null,
            trajectory: null,
            latest: null,
        };
        this.state = useState({
            isLivePolling: false,
        });
        this.pollTimer = null;
        this.pollingTripId = null;
        this.liveTickPending = false;

        onMounted(() => {
            this.initMap();
            void this.loadCurrentMap();
        });

        onWillUnmount(() => {
            if (this.pollTimer) {
                clearInterval(this.pollTimer);
                this.pollTimer = null;
            }
            if (this.resizeObserver) {
                this.resizeObserver.disconnect();
                this.resizeObserver = null;
            }
            if (this.map) {
                this.map.remove();
                this.map = null;
            }
        });

        useEffect(
            () => {
                if (this.map) {
                    void this.loadCurrentMap();
                }
            },
            () => [
                this.props.record && this.props.record.resId,
                this.props.record && this.props.record.data.position_count,
                this.props.record && this.props.record.data.live_simulation_state,
                this.getRelatedId(
                    this.props.record && this.props.record.data.route_version_id
                ),
            ]
        );
    }

    initMap() {
        if (!this.mapRef.el || this.map) return;
        if (typeof window.L === "undefined") {
            console.error("Leaflet library not loaded");
            return;
        }

        // Center default at Ambato, Ecuador: [-1.249, -78.625]
        this.map = window.L.map(this.mapRef.el).setView([-1.249, -78.625], 13);
        window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        }).addTo(this.map);

        if (typeof ResizeObserver !== "undefined") {
            this.resizeObserver = new ResizeObserver(() => {
                if (this.map) {
                    this.map.invalidateSize({ pan: false });
                }
            });
            this.resizeObserver.observe(this.mapRef.el);
        }
    }

    getRelatedId(value) {
        if (Array.isArray(value)) {
            return value[0] || false;
        }
        if (value && typeof value === "object") {
            return value.id || value.resId || false;
        }
        return value || false;
    }

    async loadCurrentMap() {
        if (!this.map) return;

        const requestId = ++this.mapRequest;
        const record = this.props.record;
        if (record && record.resId) {
            await this.loadTripData(record.resId, false, requestId);
            return;
        }

        const routeVersionId = this.getRelatedId(
            record && record.data && record.data.route_version_id
        );
        if (!routeVersionId) {
            this.renderTripMap({
                reference_polyline: [],
                stops: [],
                positions: [],
            });
            this.map.setView([-1.249, -78.625], 13);
            return;
        }

        try {
            const routeData = await this.orm.call(
                "transport.route.version",
                "get_route_editor_data",
                [[routeVersionId]]
            );
            if (requestId !== this.mapRequest) return;

            this.renderTripMap({
                route_name: routeData.route_name,
                reference_polyline: routeData.reference_polyline_coords || [],
                stops: (routeData.stops || []).map((stop) => ({
                    ...stop,
                    status: "Planificada",
                    scheduled_at: "",
                })),
                positions: [],
            });
        } catch (error) {
            console.error("Error loading planned route preview:", error);
            if (requestId === this.mapRequest) {
                this.notification.add(
                    "No se pudo cargar la vista previa de la ruta seleccionada.",
                    { type: "danger" }
                );
            }
        }
    }

    async loadTripData(tripId, isAutoRefresh = false, requestId = null) {
        try {
            const data = await this.orm.call("transport.trip", "get_map_data", [[tripId]]);
            if (requestId !== null && requestId !== this.mapRequest) return;
            if (!this.map || this.props.record.resId !== tripId) return;
            this.renderTripMap(data, isAutoRefresh);
            const simulationState = data.live_simulation_state;
            if (this.pollingTripId !== tripId || this.pollingSimulationState !== simulationState) {
                this.pollingTripId = tripId;
                this.pollingSimulationState = simulationState;
                this.setLivePolling(
                    data.state === "in_progress" ||
                    simulationState === "running" ||
                    (data.state === "scheduled" && simulationState === "done")
                );
            }
            const record = this.props.record;
            const changed = record.data.state !== data.state ||
                (simulationState && (
                    record.data.live_simulation_state !== simulationState ||
                    record.data.live_simulation_progress !== data.live_simulation_progress
                ));
            if (isAutoRefresh && changed && !record.isDirty) {
                await record.load();
                record.model.notify();
                if (data.state === "completed" && simulationState !== "running") {
                    this.setLivePolling(false);
                }
            }
        } catch (error) {
            console.error("Error loading trip map data:", error);
            if (!isAutoRefresh && (requestId === null || requestId === this.mapRequest)) {
                this.notification.add(
                    "No se pudo cargar el mapa del recorrido.",
                    { type: "danger" }
                );
            }
        }
    }

    renderTripMap(data, isAutoRefresh = false) {
        if (!this.map || !data) return;

        Object.keys(this.layers).forEach((key) => {
            if (this.layers[key]) {
                this.layers[key].remove();
                this.layers[key] = null;
            }
        });

        const bounds = [];

        // 1. Reference route polyline (Blue)
        if (data.reference_polyline && data.reference_polyline.length > 0) {
            this.layers.reference = window.L.polyline(data.reference_polyline, {
                color: "#1976D2",
                weight: 5,
                opacity: 0.75,
                dashArray: "6, 8",
            }).addTo(this.map);
            this.layers.reference.bindPopup(`<strong>Ruta Programada:</strong> ${data.route_name}`);
            data.reference_polyline.forEach((pt) => bounds.push(pt));
        }

        // 2. Route Checkpoints & Stops
        if (data.stops && data.stops.length > 0) {
            const stopGroup = window.L.layerGroup().addTo(this.map);
            data.stops.forEach((s) => {
                if (!s.latitude || !s.longitude) return;
                const pos = [s.latitude, s.longitude];
                bounds.push(pos);

                let pinClass = "georutex-stop-marker";
                if (s.stop_type === "origin") pinClass += " georutex-stop-origin";
                else if (s.stop_type === "destination") pinClass += " georutex-stop-destination";

                const icon = window.L.divIcon({
                    className: "custom-div-icon",
                    html: `<div class="${pinClass}">${s.sequence}</div>`,
                    iconSize: [32, 32],
                    iconAnchor: [16, 16],
                });

                const marker = window.L.marker(pos, { icon }).addTo(stopGroup);
                marker.bindTooltip(`Parada ${s.sequence}: ${s.name}`, {
                    direction: "top",
                    offset: [0, -14],
                });
                marker.bindPopup(`
                    <div style="font-size: 15px; line-height: 1.5;">
                        <strong>Control ${s.sequence}: ${s.name}</strong><br/>
                        <b>Tipo:</b> ${s.stop_type}<br/>
                        <b>Radio geocerca:</b> ${s.radius_m} m<br/>
                        <b>Estado visita:</b> ${s.status}<br/>
                        ${s.scheduled_at ? `<b>Programado:</b> ${s.scheduled_at}` : ""}
                    </div>
                `);

                if (s.radius_m) {
                    window.L.circle(pos, {
                        radius: s.radius_m,
                        color: s.stop_type === "origin" ? "#2E7D32" : (s.stop_type === "destination" ? "#C62828" : "#1976D2"),
                        weight: 1,
                        fillOpacity: 0.15,
                    }).addTo(stopGroup);
                }
            });
            this.layers.stops = stopGroup;
        }

        // 3. Recorded GPS trajectory (Purple line)
        if (data.positions && data.positions.length > 0) {
            const gpsCoords = data.positions.map((p) => [p.latitude, p.longitude]);
            gpsCoords.forEach((pt) => bounds.push(pt));

            this.layers.trajectory = window.L.polyline(gpsCoords, {
                color: "#7B1FA2",
                weight: 4,
                opacity: 0.85,
            }).addTo(this.map);

            const ptsGroup = window.L.layerGroup().addTo(this.map);
            data.positions.forEach((p, idx) => {
                const circle = window.L.circleMarker([p.latitude, p.longitude], {
                    radius: 3,
                    color: "#7B1FA2",
                    fillColor: p.source === "real" ? "#2E7D32" : "#E65100",
                    fillOpacity: 0.9,
                    weight: 1,
                }).addTo(ptsGroup);

                circle.bindPopup(`
                    <div style="font-size: 11px;">
                        <strong>Punto #${idx + 1}</strong><br/>
                        <b>Hora UTC:</b> ${p.fix_time_utc}<br/>
                        <b>Hora Local:</b> ${p.fix_time_local}<br/>
                        <b>Velocidad:</b> ${p.speed} km/h<br/>
                        <b>Origen:</b> ${p.source.toUpperCase()}<br/>
                    </div>
                `);
            });

            // 4. Latest position bus marker
            if (data.latest_position) {
                const lp = data.latest_position;
                const busIcon = window.L.divIcon({
                    className: "custom-div-icon",
                    html: `
                        <div class="georutex-live-bus-marker ${data.freshness}">
                            <i class="fa fa-bus" style="font-size: 14px;"></i>
                            <div class="georutex-pulse-ring"></div>
                        </div>
                    `,
                    iconSize: [32, 32],
                    iconAnchor: [16, 16],
                });

                this.layers.latest = window.L.marker([lp.latitude, lp.longitude], { icon: busIcon }).addTo(this.map);
                this.layers.latest.bindPopup(`
                    <div style="font-size: 12px; line-height: 1.4;">
                        <strong>${data.vehicle_name} (${data.vehicle_plate})</strong><br/>
                        <b>Conductor:</b> ${data.driver_name}<br/>
                        <b>Velocidad:</b> ${lp.speed} km/h<br/>
                        <b>Última captura:</b> ${lp.fix_time_local}<br/>
                        <b>Origen:</b> ${lp.source.toUpperCase()}<br/>
                        <b>Estado señal:</b> ${data.freshness.toUpperCase()}
                    </div>
                `);
            }
        }

        if (bounds.length > 0 && !isAutoRefresh) {
            this.map.fitBounds(bounds, { padding: [30, 30] });
        }
    }

    toggleLivePolling() {
        this.setLivePolling(!this.state.isLivePolling);
    }

    setLivePolling(enabled) {
        this.state.isLivePolling = enabled;
        if (this.pollTimer) {
            clearInterval(this.pollTimer);
            this.pollTimer = null;
        }
        if (enabled) {
            this.pollTimer = setInterval(() => void this.refreshLiveTrip(), 5000);
            void this.refreshLiveTrip();
        }
    }

    async refreshLiveTrip() {
        const tripId = this.props.record.resId;
        if (!tripId || this.liveTickPending) return;
        this.liveTickPending = true;
        try {
            try {
                await this.orm.call("transport.trip", "action_live_refresh", [[tripId]]);
            } catch (error) {
                console.error("Error refreshing live trip positions:", error);
            }
            if (this.map && this.state.isLivePolling && this.props.record.resId === tripId) {
                await this.loadTripData(tripId, true);
            }
        } finally {
            this.liveTickPending = false;
        }
    }

    onFitBounds() {
        if (this.map && this.layers.reference) {
            this.map.fitBounds(this.layers.reference.getBounds(), { padding: [20, 20] });
        } else if (this.map && this.layers.trajectory) {
            this.map.fitBounds(this.layers.trajectory.getBounds(), { padding: [20, 20] });
        } else if (this.map) {
            this.map.setView([-1.249, -78.625], 13);
        }
    }
}

export class TripFormDrawerHandle extends Component {
    static template = "uta_transport_monitor.TripFormDrawerHandle";
    static props = {
        ...standardFieldProps,
    };

    setup() {
        this.handleRef = useRef("handle");
        this.dragState = null;
        this.onPointerDown = this.onPointerDown.bind(this);
        this.onPointerMove = this.onPointerMove.bind(this);
        this.onPointerUp = this.onPointerUp.bind(this);
        this.onKeyDown = this.onKeyDown.bind(this);

        onMounted(() => {
            const handle = this.handleRef.el;
            handle.addEventListener("pointerdown", this.onPointerDown);
            handle.addEventListener("pointermove", this.onPointerMove);
            handle.addEventListener("pointerup", this.onPointerUp);
            handle.addEventListener("pointercancel", this.onPointerUp);
            handle.addEventListener("keydown", this.onKeyDown);
        });

        onWillUnmount(() => {
            const handle = this.handleRef.el;
            if (!handle) return;
            handle.removeEventListener("pointerdown", this.onPointerDown);
            handle.removeEventListener("pointermove", this.onPointerMove);
            handle.removeEventListener("pointerup", this.onPointerUp);
            handle.removeEventListener("pointercancel", this.onPointerUp);
            handle.removeEventListener("keydown", this.onKeyDown);
        });
    }

    getSheet() {
        const formView = this.handleRef.el.closest(".o_form_view");
        return formView && formView.querySelector(".o_form_sheet");
    }

    getHeightLimits() {
        return {
            min: 64,
            max: Math.max(64, Math.floor(window.innerHeight * 0.88)),
        };
    }

    setSheetHeight(height) {
        const sheet = this.getSheet();
        if (!sheet) return;

        const limits = this.getHeightLimits();
        const nextHeight = Math.max(limits.min, Math.min(limits.max, height));
        sheet.style.height = `${nextHeight}px`;
        this.handleRef.el.setAttribute(
            "aria-valuenow",
            String(Math.round((nextHeight / window.innerHeight) * 100))
        );
    }

    onPointerDown(event) {
        if (event.button !== 0) return;
        const sheet = this.getSheet();
        if (!sheet) return;

        this.dragState = {
            pointerId: event.pointerId,
            startY: event.clientY,
            startHeight: sheet.getBoundingClientRect().height,
        };
        if (this.handleRef.el.setPointerCapture) {
            this.handleRef.el.setPointerCapture(event.pointerId);
        }
        event.preventDefault();
    }

    onPointerMove(event) {
        if (!this.dragState || event.pointerId !== this.dragState.pointerId) return;
        this.setSheetHeight(
            this.dragState.startHeight + this.dragState.startY - event.clientY
        );
        event.preventDefault();
    }

    onPointerUp(event) {
        if (!this.dragState || event.pointerId !== this.dragState.pointerId) return;
        if (
            this.handleRef.el.releasePointerCapture &&
            this.handleRef.el.hasPointerCapture &&
            this.handleRef.el.hasPointerCapture(event.pointerId)
        ) {
            this.handleRef.el.releasePointerCapture(event.pointerId);
        }
        this.dragState = null;
    }

    onKeyDown(event) {
        const sheet = this.getSheet();
        if (!sheet) return;

        const limits = this.getHeightLimits();
        const currentHeight = sheet.getBoundingClientRect().height;
        if (event.key === "ArrowUp") {
            this.setSheetHeight(currentHeight + 48);
        } else if (event.key === "ArrowDown") {
            this.setSheetHeight(currentHeight - 48);
        } else if (event.key === "Home") {
            this.setSheetHeight(limits.max);
        } else if (event.key === "End") {
            this.setSheetHeight(limits.min);
        } else {
            return;
        }
        event.preventDefault();
    }
}

export class VehicleMapWidget extends Component {
    static template = "uta_transport_monitor.VehicleMapWidget";
    static props = {
        ...standardFieldProps,
    };

    setup() {
        this.orm = useService("orm");
        this.mapRef = useRef("vehicleMapContainer");
        this.map = null;
        this.layers = {
            trail: null,
            marker: null,
        };

        onMounted(() => {
            this.initMap();
        });

        onWillUnmount(() => {
            if (this.map) {
                this.map.remove();
                this.map = null;
            }
        });

        useEffect(
            () => {
                if (this.map && this.props.record && this.props.record.resId) {
                    void this.loadVehicleData(this.props.record.resId);
                }
            },
            () => [
                this.props.record && this.props.record.resId,
                this.props.record && this.props.record.data.last_gps_fix_time,
            ]
        );
    }

    initMap() {
        if (!this.mapRef.el || this.map) return;
        if (typeof window.L === "undefined") return;

        this.map = window.L.map(this.mapRef.el).setView([-1.249, -78.625], 13);
        window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        }).addTo(this.map);

        if (this.props.record && this.props.record.resId) {
            void this.loadVehicleData(this.props.record.resId);
        }
    }

    async loadVehicleData(vehicleId) {
        try {
            const data = await this.orm.call("fleet.vehicle", "get_vehicle_live_map_data", [[vehicleId]]);
            this.renderVehicleMap(data);
        } catch (error) {
            console.error("Error loading vehicle map data:", error);
        }
    }

    renderVehicleMap(data) {
        if (!this.map || !data) return;

        Object.keys(this.layers).forEach((key) => {
            if (this.layers[key]) {
                this.layers[key].remove();
                this.layers[key] = null;
            }
        });

        const bounds = [];

        // Trail of recent positions
        if (data.history_trail && data.history_trail.length > 0) {
            const trailCoords = data.history_trail.map((p) => [p.latitude, p.longitude]);
            trailCoords.forEach((pt) => bounds.push(pt));

            this.layers.trail = window.L.polyline(trailCoords, {
                color: "#0288D1",
                weight: 3,
                opacity: 0.6,
                dashArray: "4, 6",
            }).addTo(this.map);
        }

        // Current / latest position
        if (data.latitude && data.longitude) {
            const pos = [data.latitude, data.longitude];
            bounds.push(pos);

            const busIcon = window.L.divIcon({
                className: "custom-div-icon",
                html: `
                    <div class="georutex-live-bus-marker ${data.freshness}">
                        <i class="fa fa-bus" style="font-size: 14px;"></i>
                        <div class="georutex-pulse-ring"></div>
                    </div>
                `,
                iconSize: [32, 32],
                iconAnchor: [16, 16],
            });

            this.layers.marker = window.L.marker(pos, { icon: busIcon }).addTo(this.map);
            this.layers.marker.bindPopup(`
                <div style="font-size: 12px; line-height: 1.4;">
                    <strong>${data.name} (${data.license_plate})</strong><br/>
                    <b>Conductor:</b> ${data.driver_name}<br/>
                    <b>Velocidad:</b> ${data.speed} km/h<br/>
                    <b>Hora local:</b> ${data.fix_time_local}<br/>
                    <b>Estado de señal:</b> ${data.freshness.toUpperCase()}<br/>
                    <b>Tipo:</b> ${data.is_simulated ? "SIMULADO" : (data.is_physical_accredited ? "REAL ACREDITADO" : "NO ACREDITADO")}
                </div>
            `);
        }

        if (bounds.length > 0) {
            this.map.fitBounds(bounds, { padding: [40, 40] });
        }
    }
}

registry.category("fields").add("trip_map_widget", TripMapWidget);
registry.category("fields").add("trip_form_drawer_handle", TripFormDrawerHandle);
registry.category("fields").add("vehicle_map_widget", VehicleMapWidget);

