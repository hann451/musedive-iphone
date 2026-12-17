#if !LAB_PAD
import ActivityKit
import UIKit
import OSLog

@MainActor
final class TalkActivity {
    private typealias Live = Activity<TalkActivityAttributes>
    private typealias State = TalkActivityAttributes.ContentState
    private var activity: Live?
    private var observation: Task<Void, Never>?
    private var update: Task<Void, Never>?
    private var restore: Task<Void, Never>?
    private var recentResult: (state: State, until: ContinuousClock.Instant)?
    private var phase = TalkPhase.idle
    private var lastMeter = 0
    private var lastChange = Date.distantPast
    var onLoss: (() -> Void)?

    static let widgetExtensionName = "AdvPilotWidgets.appex"

    /// Explicit check for the embedded widget extension: slim builds strip `AdvPilotWidgets.appex` from `PlugIns/`,
    /// so without it we disable Live Activities and let results fall back to local notifications.
    static var hasWidgetExtension: Bool {
        guard let plugInsURL = Bundle.main.builtInPlugInsURL else { return false }
        return FileManager.default.fileExists(atPath: plugInsURL.appendingPathComponent(widgetExtensionName).path)
    }

    var enabled: Bool { Self.hasWidgetExtension && ActivityAuthorizationInfo().areActivitiesEnabled }
    var active: Bool { Self.hasWidgetExtension && activity?.activityState == .active }

    func begin() -> Bool {
        restore?.cancel()
        recentResult = nil
        if active { return true }
        guard enabled else { return false }
        clearLeftovers()
        let state = State(phase: TalkPhase.preparing.title, line: TalkPhase.preparing.hint,
                          symbol: TalkPhase.preparing.symbol, meter: nil, talkPhase: .preparing)
        do {
            let live = try Live.request(attributes: TalkActivityAttributes(),
                                        content: ActivityContent(state: state, staleDate: nil))
            activity = live
            observation?.cancel()
            observation = Task { [weak self] in
                for await status in live.activityStateUpdates {
                    guard !Task.isCancelled, self?.activity?.id == live.id else { break }
                    if status != .active { self?.onLoss?(); break }
                }
            }
            if !active { end(String(localized: "Could not start")); return false }
            return true
        } catch {
            Logger().error("Talk Live Activity request failed: \(error.localizedDescription, privacy: .private)")
            return false
        }
    }

    /// Ends what an earlier run of the app left up: a Live Activity outlives the process, and would go on saying
    /// 「話してください」 with nobody listening.
    func clearLeftovers() {
        for old in Live.activities where old.id != activity?.id {
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    /// The same phase again (shown early for its banner, then by the turn) updates without a second banner.
    func show(_ next: TalkPhase) {
        restore?.cancel()
        recentResult = nil
        let repeated = next == phase
        phase = next
        lastMeter = 0
        lastChange = .now
        publish(alert: !repeated && next.banner(inBackground: UIApplication.shared.applicationState != .active))
    }

    /// Over another app, says why a turn ended without an answer; inside the app the screen says it.
    func report(_ title: String, _ line: String) {
        guard UIApplication.shared.applicationState != .active else { return }
        publish(State(phase: title, line: line, symbol: "exclamationmark.triangle.fill", meter: nil),
                banner: AlertConfiguration(title: Self.shown(title), body: Self.shown(line), sound: .default))
    }

    func preparationHint(_ text: String) {
        publish(State(phase: TalkPhase.preparing.title, line: text, symbol: TalkPhase.preparing.symbol,
                      meter: nil, talkPhase: .preparing), banner: nil)
    }

    func level(_ value: Double) {
        let meter = phase.meter(value)
        // ActivityKit has a limited update budget. Never send the raw microphone stream.
        guard phase == .listening, meter != lastMeter, Date().timeIntervalSince(lastChange) >= 1 else { return }
        lastMeter = meter
        lastChange = .now
        publish(alert: false)
    }

    private func publish(alert: Bool) {
        let state = State(phase: phase.title, line: phase.hint, symbol: phase.symbol,
                          meter: phase == .listening ? lastMeter : nil, talkPhase: phase)
        publish(state, banner: alert ? AlertConfiguration(title: Self.shown(phase.title), body: Self.shown(phase.hint), sound: .default) : nil)
    }

    private func publish(_ state: State, banner: AlertConfiguration?) {
        guard let activity, active else { return }
        let previous = update
        update = Task {
            await previous?.value
            guard activity.activityState == .active else { return }
            await activity.update(ActivityContent(state: state, staleDate: nil), alertConfiguration: banner)
        }
    }

    /// Text already in the reader's language (or Muse's own words), handed on as it is.
    private static func shown(_ text: String) -> LocalizedStringResource { LocalizedStringResource(stringLiteral: text) }

    func result(ok: Bool, sound: Bool, ending: Bool, reply: String?) {
        let text = FinishNotice.text(ok: ok, reply: reply)
        let mark = ok ? "checkmark.circle.fill" : "xmark.circle.fill"
        let state = State(phase: text.title, line: text.body,
                          symbol: FinishNotice.message(reply) == nil ? mark : "text.bubble.fill", meter: nil)
        // ActivityKit requires an AlertSound even for a visual-only alert.
        publish(state, banner: AlertConfiguration(title: Self.shown(text.title), body: Self.shown(text.body),
                                                  sound: sound ? .default : .named("FinishSilent.wav")))
        let until = ContinuousClock.now + .seconds(FinishNotice.bannerSeconds)
        recentResult = ending ? nil : (state, until)
        scheduleRestore(until: until, endingWith: ending ? state : nil)
    }

    func endWithRecentResult() -> Bool {
        guard let recentResult, ContinuousClock.now < recentResult.until else { return false }
        scheduleRestore(until: recentResult.until, endingWith: recentResult.state)
        return true
    }

    private func scheduleRestore(until: ContinuousClock.Instant, endingWith state: State?) {
        restore?.cancel()
        let published = update
        restore = Task { [weak self] in
            await published?.value
            try? await Task.sleep(until: until)
            guard !Task.isCancelled, let self else { return }
            if let state { self.end(state) } else { self.show(self.phase) }
        }
    }

    func end(_ title: String, line: String = "") {
        end(State(phase: title, line: line, symbol: "mic.slash.fill", meter: nil, talkPhase: nil))
    }

    private func end(_ state: State) {
        restore?.cancel()
        recentResult = nil
        observation?.cancel()
        guard let activity else { return }
        self.activity = nil
        phase = .idle
        let previous = update
        update = nil
        Task {
            await previous?.value
            await activity.end(ActivityContent(state: state, staleDate: nil), dismissalPolicy: .after(.now + 5))
        }
    }
}
#endif
