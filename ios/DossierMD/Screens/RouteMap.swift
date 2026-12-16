import MapKit
import SwiftUI

// Port of the GPS-route renderers in android ui/ExerciseScreen.kt (RouteSection / RouteMapView /
// ElevationCanvas) plus the client-side geo math (TWIN of web/src/lib/workouts.ts). A cardio
// session's decrypted track is lazy-loaded through the boundary and drawn as an MKPolyline on a
// REAL MapKit basemap (product decision 2026-07-23 — free, native; twin of web Leaflet+OSM and
// Android osmdroid) plus a dependency-free elevation profile. The render extent is still derived
// client-side from the decrypted points (never a Tier-0 bbox — the Strava-heatmap lesson).
//
// The Kotlin file's file-private geo helpers that this file needs are `internal` here.
// NB: the on-device GPS *recorder* (Android's GpsRecorderCard / RouteRecorder foreground service)
// is not ported — iOS is import + viewer only, like web (a recorded parity exception).

// MARK: - client-side geo math (twin of web lib/workouts.ts)

private func haversineM(_ a: RoutePoint, _ b: RoutePoint) -> Double {
    let r = 6_371_000.0
    let toRad = Double.pi / 180
    let dLat = (b.lat - a.lat) * toRad
    let dLng = (b.lng - a.lng) * toRad
    let la1 = a.lat * toRad
    let la2 = b.lat * toRad
    let sLat = sin(dLat / 2)
    let sLng = sin(dLng / 2)
    let h = sLat * sLat + cos(la1) * cos(la2) * sLng * sLng
    return 2 * r * asin(min(1.0, sqrt(h)))
}

/// Cumulative along-track distance (metres) at each point — drives the elevation X axis.
func cumulativeDistances(_ pts: [RoutePoint]) -> [Double] {
    if pts.isEmpty { return [] }
    var out = [0.0]
    for i in 1..<pts.count { out.append(out[i - 1] + haversineM(pts[i - 1], pts[i])) }
    return out
}

struct ElevationStatsK {
    let gain: Int
    let loss: Int
    let min: Double?
    let max: Double?
}

/// Hysteresis-thresholded elevation gain/loss (2 m dead-band, matching the server summary) plus
/// the min/max over the track. Twin: web lib/workouts.ts elevationStats.
func elevationStats(_ pts: [RoutePoint]) -> ElevationStatsK {
    let threshold = 2.0
    var gain = 0.0
    var loss = 0.0
    var minE: Double? = nil
    var maxE: Double? = nil
    var prev: Double? = nil
    for p in pts {
        guard let e = p.ele else { continue }
        minE = minE.map { Swift.min($0, e) } ?? e
        maxE = maxE.map { Swift.max($0, e) } ?? e
        if let pv = prev {
            if e - pv >= threshold { gain += e - pv; prev = e }
            else if pv - e >= threshold { loss += pv - e; prev = e }
        } else {
            prev = e
        }
    }
    return ElevationStatsK(gain: Int(gain.rounded()), loss: Int(loss.rounded()), min: minE, max: maxE)
}

// MARK: - route panel

/// The GPS route panel for a cardio session — lazy-loads the track, then shows summary stats,
/// the route on a real MapKit basemap, and an elevation profile. Twin of the web
/// `RouteCard` in `components/RouteMap.tsx` and the Android RouteSection.
struct RouteSection: View {
    let repo: DossierMDRepository
    let familyId: String
    let s: WorkoutSessionOut

    @State private var route: LoadState<WorkoutRouteOut> = .loading

    var body: some View {
        let points = route.value?.points ?? []
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 16) {
                RouteStat(label: "Distance", value: formatDistanceW(s.total_distance_m ?? 0.0))
                let knownMoving = (s.moving_seconds.map { $0 >= 0 } ?? false) || movingTimeLabel(s.source, s.duration_min) == "Moving"
                let movingLabel = knownMoving ? movingTimeLabel(s.source, s.duration_min) : "Duration"
                let moving = sessionDurationSeconds(s)
                RouteStat(label: movingLabel, value: moving == 0 && knownMoving ? "0s" : formatDurationW(moving))
                RouteStat(label: "Elev ↑", value: s.elevation_gain_m.map { "\(Int($0)) m" } ?? "—")
                if (s.break_count ?? 0) > 0 {
                    RouteStat(label: "Breaks", value: "\(s.break_count!)")
                }
            }
            if points.count >= 2 {
                RouteMapView(points: points)
                    .frame(height: 220)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .accessibilityLabel("Route map, \(points.count) GPS points")
                ElevationCanvas(points: points)
            } else if route.isLoading {
                CenteredLoader()
            }
        }
        .loadTask(id: s.id, into: $route) { [repo] in
            try await repo.api.workoutRoute(familyId, s.id)
        }
    }
}

private struct RouteStat: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(value).font(.subheadline).fontWeight(.semibold)
            MutedText(label)
        }
    }
}

// MARK: - route map on a real basemap

/// GPS route on a REAL basemap (product decision 2026-07-23 — twin of web `BasemapRouteMap`
/// and Android `RouteMapView`): native MapKit (free) with the decrypted track drawn as an
/// MKPolyline and sage/clay start/end dots. Points of interest are hidden to keep the
/// clinical calm; the map fits itself to the route's bounds.
struct RouteMapView: UIViewRepresentable {
    let points: [RoutePoint]

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> MKMapView {
        let map = MKMapView()
        map.delegate = context.coordinator
        map.isRotateEnabled = false
        map.isPitchEnabled = false
        map.pointOfInterestFilter = .excludingAll
        return map
    }

    func updateUIView(_ map: MKMapView, context: Context) {
        map.removeOverlays(map.overlays)
        map.removeAnnotations(map.annotations)
        let coords = points
            .filter { $0.lat.isFinite && $0.lng.isFinite }
            .map { CLLocationCoordinate2D(latitude: $0.lat, longitude: $0.lng) }
        guard coords.count >= 2 else { return }
        let line = MKPolyline(coordinates: coords, count: coords.count)
        map.addOverlay(line)
        let start = MKPointAnnotation()
        start.coordinate = coords.first!
        start.title = "Start"
        let end = MKPointAnnotation()
        end.coordinate = coords.last!
        end.title = "End"
        map.addAnnotations([start, end])
        map.setVisibleMapRect(
            line.boundingMapRect,
            edgePadding: UIEdgeInsets(top: 24, left: 24, bottom: 24, right: 24),
            animated: false
        )
    }

    final class Coordinator: NSObject, MKMapViewDelegate {
        func mapView(_ mapView: MKMapView, rendererFor overlay: MKOverlay) -> MKOverlayRenderer {
            guard let line = overlay as? MKPolyline else { return MKOverlayRenderer(overlay: overlay) }
            let r = MKPolylineRenderer(polyline: line)
            r.strokeColor = UIColor(Color.brandPrimary)
            r.lineWidth = 4
            r.lineCap = .round
            r.lineJoin = .round
            return r
        }

        func mapView(_ mapView: MKMapView, viewFor annotation: MKAnnotation) -> MKAnnotationView? {
            guard annotation is MKPointAnnotation else { return nil }
            let id = "routeDot"
            let v = mapView.dequeueReusableAnnotationView(withIdentifier: id)
                ?? MKAnnotationView(annotation: annotation, reuseIdentifier: id)
            v.annotation = annotation
            let isStart = (annotation.title ?? nil) == "Start"
            let color = UIColor(isStart ? toneColor(.SAGE) : toneColor(.CLAY))
            let size: CGFloat = 14
            v.image = UIGraphicsImageRenderer(size: CGSize(width: size, height: size)).image { ctx in
                let rect = CGRect(x: 0, y: 0, width: size, height: size).insetBy(dx: 1.5, dy: 1.5)
                ctx.cgContext.setFillColor(color.cgColor)
                ctx.cgContext.fillEllipse(in: rect)
                ctx.cgContext.setStrokeColor(UIColor.white.cgColor)
                ctx.cgContext.setLineWidth(2)
                ctx.cgContext.strokeEllipse(in: rect)
            }
            v.centerOffset = .zero
            return v
        }
    }
}

// MARK: - elevation profile

struct ElevationCanvas: View {
    let points: [RoutePoint]

    var body: some View {
        let withEle = points.filter { $0.ele != nil }
        if withEle.count >= 2 {
            let es = elevationStats(points)
            let dist = cumulativeDistances(points)
            let maxD = (dist.last ?? 1.0).nonZeroPositive
            let minE = es.min ?? 0.0
            let maxE = es.max ?? 1.0
            let spanE = (maxE - minE).nonZeroPositive
            VStack(alignment: .leading, spacing: 4) {
                MutedText("Elevation \(Int(minE))–\(Int(maxE)) m over \(String(format: "%.1f", maxD / 1000)) km")
                Canvas { ctx, size in
                    let w = Double(size.width)
                    let h = Double(size.height)
                    func px(_ i: Int) -> CGPoint {
                        let e = points[i].ele ?? minE
                        return CGPoint(
                            x: (dist[i] / maxD) * w,
                            y: (1 - (e - minE) / spanE) * h
                        )
                    }
                    var area = Path()
                    var stroke = Path()
                    var started = false
                    for i in points.indices where points[i].ele != nil {
                        let o = px(i)
                        if !started {
                            area.move(to: CGPoint(x: 0, y: h)); area.addLine(to: o)
                            stroke.move(to: o); started = true
                        } else {
                            area.addLine(to: o); stroke.addLine(to: o)
                        }
                    }
                    area.addLine(to: CGPoint(x: w, y: h))
                    area.closeSubpath()
                    ctx.fill(area, with: .color(Color.brandPrimary.opacity(0.18)))
                    ctx.stroke(stroke, with: .color(Color.brandPrimary), style: StrokeStyle(lineWidth: 3, lineJoin: .round))
                }
                .frame(height: 90)
                .frame(maxWidth: .infinity)
                .accessibilityLabel("Elevation profile, \(Int(es.min ?? 0)) to \(Int(es.max ?? 0)) metres")
            }
        }
    }
}

private extension Double {
    /// 1.0 when this is ≤ 0 (span/axis guards).
    var nonZeroPositive: Double { self <= 0 ? 1.0 : self }
}
