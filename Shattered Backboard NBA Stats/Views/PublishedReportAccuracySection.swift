import Foundation
import SwiftUI

private struct PublishedReportAccuracy: Decodable {
    let graded: Int
    let total: Int
    let summaries: [PublishedReportStatSummary]
}

private struct PublishedReportStatSummary: Decodable, Identifiable {
    var id: String { stat + (measurementType ?? "forecast") }
    let stat: String
    let measurementType: String?
    let targetsReached: Int?
    let graded: Int
    let meanAbsoluteError: Double
    let baselineMeanAbsoluteError: Double?
    let pairedModelMeanAbsoluteError: Double?
}

struct PublishedReportAccuracySection: View {
    @State private var accuracy: PublishedReportAccuracy?
    @State private var isLoading = false
    @State private var loadFailed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("Published AI report results", systemImage: "chart.bar.doc.horizontal")
                .font(.headline)
            if let accuracy {
                Text("\(accuracy.graded) of \(accuracy.total) published picks matched to verified pregame results.")
                    .font(.subheadline)
                Text("Forecasts show average error; lower is better. Targets show how often the listed milestone was reached. Unmatched outcomes are excluded.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                ForEach(accuracy.summaries) { summary in
                    PublishedReportStatRow(summary: summary)
                }
                if accuracy.summaries.isEmpty {
                    Text("No verified results are available yet.")
                        .font(.caption)
                }
            } else if isLoading {
                ProgressView("Loading published results…")
            } else if loadFailed {
                Text("Published report results are unavailable. Your saved on-device results remain below.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Button("Refresh report results") {
                Task { await refresh() }
            }
            .font(.caption)
            .disabled(isLoading)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(Color.skyCard, in: RoundedRectangle(cornerRadius: 16))
        .overlay(RoundedRectangle(cornerRadius: 16).stroke(Color.skyBorder, lineWidth: 1))
        .task { await refresh() }
    }

    private func refresh() async {
        guard !isLoading else { return }
        isLoading = true
        defer { isLoading = false }
        do {
            let base = LocalDataService.shared.serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
            guard let url = URL(string: base.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/nba/report_accuracy") else {
                throw URLError(.badURL)
            }
            var request = URLRequest(url: url)
            request.cachePolicy = .reloadIgnoringLocalCacheData
            request.timeoutInterval = 60
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
                throw URLError(.badServerResponse)
            }
            accuracy = try JSONDecoder().decode(PublishedReportAccuracy.self, from: data)
            loadFailed = false
        } catch is CancellationError {
            return
        } catch {
            if !Task.isCancelled { loadFailed = true }
        }
    }
}

private struct PublishedReportStatRow: View {
    let summary: PublishedReportStatSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("\(summary.stat) · \(summary.graded) results")
                .font(.subheadline.bold())
            if summary.measurementType == "milestone", let reached = summary.targetsReached {
                Text("Targets reached: \(reached) of \(summary.graded)")
                    .font(.caption)
            } else {
                Text("Forecast mean error: \(summary.meanAbsoluteError, format: .number.precision(.fractionLength(2)))")
                    .font(.caption)
            }
            if let baseline = summary.baselineMeanAbsoluteError,
               let paired = summary.pairedModelMeanAbsoluteError {
                Text("Matched comparison — AI: \(paired, format: .number.precision(.fractionLength(2))); recent-average baseline: \(baseline, format: .number.precision(.fractionLength(2)))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 4)
    }
}
