import Foundation
import Observation

struct GameReport: Codable, Identifiable, Equatable {
    let gameID: String
    let analysis: String
    let publishedAt: Date
    let evidence: [String]
    let predictions: [GameReportPrediction]
    let policyVersion: String

    var id: String { gameID }
}

struct GameReportPrediction: Codable, Identifiable, Equatable {
    let id: String
    let label: String
    let rationale: String
    let market: String
    let comparisonLine: Double?
}

@MainActor
@Observable
final class GameReportStore {
    static let shared = GameReportStore()

    enum Status: Equatable {
        case pending
        case generating
        case unavailable
        case failed(String)
        case published(GameReport)
    }

    private(set) var statuses: [String: Status] = [:]
    private var refreshTask: Task<Void, Never>?
    private let cacheKey = "publishedGameReports.v1"

    private init() { loadCache() }

    func status(for gameID: String) -> Status { statuses[gameID] ?? .pending }

    func refresh(games: [ScheduleGame]) {
        guard refreshTask == nil else { return }
        let ids = games.compactMap { $0.gameID ?? $0.id }.filter { !$0.isEmpty }
        guard !ids.isEmpty else { return }
        refreshTask = Task {
            defer { refreshTask = nil }
            for id in ids where statuses[id] == nil { statuses[id] = .generating }
            do {
                let reports = try await fetch(ids: ids)
                let returned = Set(reports.map(\.gameID))
                for report in reports { statuses[report.gameID] = .published(report) }
                for id in ids where !returned.contains(id) && statuses[id] == .generating {
                    statuses[id] = .unavailable
                }
                saveCache()
            } catch {
                for id in ids where statuses[id] == .generating { statuses[id] = .failed("Report refresh failed. Showing the last saved report when available.") }
            }
        }
    }

    private func fetch(ids: [String]) async throws -> [GameReport] {
        let base = UserDefaults.standard.string(forKey: SportConfig.serverURLKey) ?? SportConfig.baseURL
        guard var components = URLComponents(string: base + "/nba/game_reports") else { throw URLError(.badURL) }
        components.queryItems = [URLQueryItem(name: "game_ids", value: ids.joined(separator: ","))]
        guard let url = components.url else { throw URLError(.badURL) }
        let (data, response) = try await URLSession.shared.data(from: url)
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else { throw URLError(.badServerResponse) }
        return try JSONDecoder.gameReports.decode(GameReportEnvelope.self, from: data).reports
    }

    private func loadCache() {
        guard let data = UserDefaults.standard.data(forKey: cacheKey),
              let reports = try? JSONDecoder.gameReports.decode([GameReport].self, from: data) else { return }
        statuses = Dictionary(uniqueKeysWithValues: reports.map { ($0.gameID, .published($0)) })
    }

    private func saveCache() {
        let reports = statuses.values.compactMap { if case let .published(report) = $0 { report } else { nil } }
        UserDefaults.standard.set(try? JSONEncoder.gameReports.encode(reports), forKey: cacheKey)
    }
}

private struct GameReportEnvelope: Codable { let reports: [GameReport] }

private extension JSONDecoder {
    static var gameReports: JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return decoder
    }
}

private extension JSONEncoder {
    static var gameReports: JSONEncoder {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        return encoder
    }
}
