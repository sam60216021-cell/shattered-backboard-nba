import Foundation

/// Uses observed same-team games to adjust minutes for current teammate absences.
/// Missing team box scores never count as evidence that a teammate did not play.
enum RotationMinutesEstimator {
    static func estimates(players: [Player], game: ScheduleGame, logs: [GameLog]) -> [String: Double] {
        let prior = logs.filter {
            $0.gameDate < game.date && $0.season == SportConfig.currentSeason && $0.minutesSeconds != nil
        }
        let byPlayer = Dictionary(grouping: prior) { $0.playerID ?? "" }
        let byTeamDate = Dictionary(grouping: prior) { "\($0.team ?? "")|\($0.gameDate)" }
        let completeGames = byTeamDate.filter { _, rows in
            let unique = Set(rows.compactMap(\.playerID))
            return unique.count == rows.count && rows.reduce(0) { $0 + $1.min } >= 239
        }
        var result: [String: Double] = [:]
        for player in players {
            guard let team = player.team else { continue }
            let missing = team == game.awayTeam ? game.missingAwayPlayers : game.missingHomePlayers
            let status = missing.first { $0.name?.caseInsensitiveCompare(player.name) == .orderedSame }
            if isOut(status?.status) {
                result[player.playerID] = 0
                continue
            }
            let history = (byPlayer[player.playerID] ?? []).filter { $0.team == team }.sorted { $0.gameDate > $1.gameDate }
            let recent = Array(history.prefix(5))
            guard !recent.isEmpty else { continue }
            var minutes = recent.map(\.min).reduce(0, +) / Double(recent.count)
            let absentIDs = Set(players.filter { candidate in
                candidate.team == team && missing.contains {
                    $0.name?.caseInsensitiveCompare(candidate.name) == .orderedSame && isOut($0.status)
                }
            }.map(\.playerID))
            if !absentIDs.isEmpty {
                let comparable = history.prefix(20).filter { row in
                    guard let teamRows = completeGames["\(team)|\(row.gameDate)"] else { return false }
                    let played = Set(teamRows.filter { $0.min > 0 }.compactMap(\.playerID))
                    return played.isDisjoint(with: absentIDs)
                }
                if comparable.count >= 3 {
                    let mean = comparable.map(\.min).reduce(0, +) / Double(comparable.count)
                    minutes = minutes * 0.6 + mean * 0.4
                }
            }
            if let reason = status?.reason, let cap = explicitMinutesCap(reason) {
                minutes = min(minutes, cap)
            }
            result[player.playerID] = max(0, min(48, minutes))
        }
        return result
    }

    static func isOut(_ status: String?) -> Bool {
        ["OUT", "INACTIVE", "SUSPENDED", "OUT FOR SEASON"].contains((status ?? "").uppercased())
    }

    static func explicitMinutesCap(_ reason: String) -> Double? {
        let patterns = [
            #"(?:limited to|capped at)\s+(\d{1,2})\s+minutes"#,
            #"(\d{1,2})[- ]minute\s+(?:limit|restriction|cap)"#
        ]
        return patterns.compactMap { pattern -> Double? in
            guard let regex = try? NSRegularExpression(pattern: pattern, options: .caseInsensitive),
                  let match = regex.firstMatch(in: reason, range: NSRange(reason.startIndex..., in: reason)),
                  let range = Range(match.range(at: 1), in: reason),
                  let value = Double(reason[range]), value > 0, value <= 48 else { return nil }
            return value
        }.min()
    }
}
