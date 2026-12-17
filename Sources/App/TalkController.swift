#if !LAB_PAD
import UIKit
import AudioToolbox
import Combine
import SwiftUI

@MainActor
final class TalkController: ObservableObject {
    typealias State = TalkPhase

    @Published private(set) var state = State.idle
    @Published private(set) var status = TalkController.restingStatus
    @Published private(set) var heard = ""
    @Published private(set) var reply = ""
    @Published private(set) var level = 0.0

    static var restingStatus: String {
        String(localized: "Touch the face to talk to Muse. If MuseDive is not prepared yet, it prepares first.")
    }

    private let session: PilotSession
    private let recorder = VoiceRecorder()
    private let speaker = ReplySpeaker()
    let activity = TalkActivity()
    private var task: Task<Void, Never>?

    /// The board, screen sharing and pointer are up and instructions are awaited; Muse can still connect in the turn.
    var preparedHere: Bool { session.phase == .waiting && session.prepared }

    /// Includes queued speech so the stop button stays available through the last sentence.
    var speaking: Bool { speaker.speaking }

    var turnUnderWay: Bool { task != nil }

    var live: Bool { activity.active }
    var activitiesEnabled: Bool { activity.enabled }
    func announce() -> Bool { activity.begin() }

    /// Runs as a shortcut finishes: iOS ends the app when an AudioRecordingIntent finishes with the microphone in use
    /// and no Live Activity up, so without one the microphone closes (with the floating agent that holds it).
    func protectAudio() {
        guard !live else { return }
        if TalkAudio.holdOpen { session.bubble.hide() }
        if recorder.open || speaker.speaking { cancel(); recorder.close() }
        TalkAudio.release()
    }

    /// Keeps a Live Activity up for the floating agent's open microphone when a shortcut ends without a turn.
    func holdLive() {
        guard TalkAudio.holdOpen, activity.begin() else { return }
        activity.show(.idle)
    }

    /// Waits while a turn gets going, until it listens or is over.
    func untilListening(seconds: Double) async {
        let end = Date().addingTimeInterval(seconds)
        while task != nil, state == .preparing {
            guard !Task.isCancelled, live else { cancel(); return }
            guard Date() < end else {
                fail(String(localized: "Preparing is taking long. Open \(AppName.display) to check."))
                cancel()
                return
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
    }

    /// Waits while a text turn prepares and connects to Muse, until sending begins or the turn ends.
    func untilSending(seconds: Double) async {
        let end = Date().addingTimeInterval(seconds)
        while task != nil, state == .preparing {
            guard !Task.isCancelled else { cancel(); return }
            guard Date() < end else {
                fail(String(localized: "Preparing is taking long. Open \(AppName.display) to check."))
                cancel()
                return
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
    }

    /// The floating agent keeps the microphone open between turns: over another app it could not open it again.
    func keepMicOpen() -> Bool { recorder.keepOpen() }
    func closeMic() {
        recorder.close()
        if task == nil { activity.end(String(localized: "Ended")) }
    }
    var micOpen: Bool { recorder.open }

    init(session: PilotSession) {
        self.session = session
        recorder.onLevel = { [weak self] in self?.level = $0; self?.activity.level($0) }
        // Only the turn goes: outside a shortcut nothing ends the app, and the floating agent keeps its microphone.
        activity.onLoss = { [weak self] in self?.cancel() }
        activity.clearLeftovers()
    }

    func talk(shortcut: TalkRoute? = nil) {
        if state == .listening { recorder.stop(); return }
        if task != nil { cancel(); return }
        state = .preparing
        heard = ""
        reply = ""
        status = shortcut == .control || session.screen.isSharing ? String(localized: "Preparing") : String(localized: "Press “\(SystemPath.shareEntireScreen())”")
        failure = nil
        task = Task { [weak self] in
            guard let self else { return }
            await turn(shortcut: shortcut)
            let stopped = Task.isCancelled && failure == nil
            if stopped { status = String(localized: "Conversation stopped") }
            task = nil
            state = .idle
            level = 0
            finishActivity(signal: session.workSignal, failure: failure, stopped: stopped)
        }
    }

    func sendText(_ message: String, shortcut: TalkRoute? = nil) {
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if task != nil { cancel(); return }
        state = .preparing
        heard = trimmed
        reply = ""
        status = shortcut == .control || session.screen.isSharing ? String(localized: "Preparing") : String(localized: "Press “\(SystemPath.shareEntireScreen())”")
        failure = nil
        task = Task { [weak self] in
            guard let self else { return }
            let resultIDBefore = session.workSignal.resultID
            let noReply = await textTurn(message: trimmed, shortcut: shortcut)
            let stopped = Task.isCancelled && failure == nil
            if stopped { status = String(localized: "Conversation stopped") }
            task = nil
            state = .idle
            level = 0
            let workNotified = session.workSignal.resultID != nil && session.workSignal.resultID != resultIDBefore
            finishTextActivity(signal: session.workSignal, failure: failure, stopped: stopped,
                               noReply: noReply, workNotified: workNotified)
        }
    }

    private(set) var automaticStartup = false
    private(set) var sendingStartupInput = false

    func withStartupInput<T>(_ action: () async -> T) async -> T {
        sendingStartupInput = true
        defer { sendingStartupInput = false }
        return await action()
    }

    func preparationHint(_ text: String) {
        guard state == .preparing else { return }
        status = text
        activity.preparationHint(text)
    }

    private var preparingSession = false
    /// Why the turn ended without an answer, for the banner over another app.
    private var failure: String?

    private func fail(_ text: String, inApp: String? = nil, line: Int = #line) {
        IntentTrace.note("talk failure line=\(line)")
        status = inApp ?? text
        failure = text
    }

    func cancel() {
        IntentTrace.note("talk cancel phase=\(state)")
        task?.cancel()
        if preparingSession, !preparedHere { session.stop() }
        recorder.stop()
        speaker.stop()
    }

    private func change(_ phase: State) {
        guard phase != state else { return }
        state = phase
        status = phase.hint
        activity.show(phase)
    }

    private func turn(shortcut: TalkRoute?) async {
        let fromShortcut = shortcut != nil
        defer { automaticStartup = false }
        if shortcut == .foreground {
            // 5 s: continueInForeground returns before the app is active, and the Live Activity and the share sheet need it.
            guard await until(5, { UIApplication.shared.applicationState == .active }), !Task.isCancelled else { return }
        }
        guard !Task.isCancelled else { return }
        speaker.stop()
        let hasActivity = activity.begin()
        guard hasActivity || !fromShortcut else {
            fail(String(localized: "The Live Activity could not start. Open \(AppName.display) and touch the face to talk."))
            return
        }
        activity.show(.preparing)
        guard await VoiceRecorder.permitted() else {
            fail(String(localized: "The microphone is not allowed. Turn on \(SystemPath.text(.appMicrophone))."))
            return
        }
        guard !Task.isCancelled else { return }
        guard await prepareSessionAndMuse(shortcut: shortcut) else { return }
        let foreground = UIApplication.shared.applicationState == .active
        guard !Task.isCancelled, preparedHere,
              TalkRoute.canRecord(shortcut: fromShortcut, foreground: foreground, live: activity.active,
                                  micHeld: TalkAudio.holdOpen && recorder.open) else {
            fail(String(localized: "Preparation ran out. Press again."))
            return
        }
        // Over another app the banner says "speak now"; it goes up with the start tone, and listening starts once its
        // own sound is over, so neither is taken for the user's speech.
        let heard = await recorder.record(lead: foreground ? VoiceRecorder.toneSeconds : VoiceRecorder.bannerSeconds, onStart: {
            AudioServicesPlaySystemSound(1113)
            AudioServicesPlaySystemSound(kSystemSoundID_Vibrate)
            if !foreground { self.activity.show(.listening) }
        }, onReady: { [weak self] in
            self?.change(.listening)
            if fromShortcut { IntentTrace.note("listening background=\(!foreground) prepared=\(self?.preparedHere == true) muse=\(self?.session.muse.connected == true)") }
        })
        if heard != nil { AudioServicesPlaySystemSound(1114) }
        guard !Task.isCancelled else { return }
        guard let samples = heard else {
            fail(String(localized: "Could not open the microphone. Opening \(AppName.display) brings it back."))
            return
        }
        guard !samples.isEmpty else {
            fail(String(localized: "Could not catch your voice. Please try again."))
            return
        }
        guard preparedHere, session.muse.connected else {
            fail(String(localized: "Preparation ran out. Press again."))
            return
        }
        change(.sending)
        let outcome = await session.muse.voiceTurn(
            pcm16k: samples,
            onHeard: { [weak self] words in
                guard let self, self.task?.isCancelled == false else { return }
                self.heard = words
                let before = self.state
                self.change(before.afterTranscript)
                if WorkCue.heard(from: before, to: self.state) { self.session.workSignal.heard() }
            },
            onReply: { [weak self] text in
                guard let self, self.task?.isCancelled == false else { return }
                self.session.workSignal.replied(text)
                self.change(.answering)
                self.reply = self.reply.isEmpty ? text : self.reply + "\n" + text
                self.speaker.say(text)
            })
        while speaker.speaking, !Task.isCancelled { try? await Task.sleep(for: .milliseconds(100)) }
        if fromShortcut { IntentTrace.note("talk response=\(!reply.isEmpty)") }
        switch outcome {
        case .replied:
            status = String(localized: "Muse answered")
        case .noReply:
            status = String(localized: "No reply from Muse (the work may still be going on)")
        case .failed(let why):
            fail(why)
        }
    }

    private func prepareSessionAndMuse(shortcut: TalkRoute?) async -> Bool {
        guard session.muse.paired else {
            fail(String(localized: "Muse is not connected yet. Set it up in Details › Connect Muse."))
            return false
        }
        automaticStartup = shortcut == .foreground && !session.screen.isSharing
            && !session.busy
        if !preparedHere {
            preparingSession = !session.busy
            if preparingSession {
                if shortcut == .control { session.resumeForShortcut() }
                else { session.prepareAndWait(shareFirst: true) }
            }
            // 210 s: the longest preparation (the board 15 s, the sharing sheet 90 s, back in the app 60 s, the pointer adjustment).
            let completed = await until(210, { self.preparedHere || !self.session.busy })
            if !completed, preparingSession, !Task.isCancelled { session.stop() }
            preparingSession = false
            guard !Task.isCancelled else { return false }
            guard preparedHere else {
                fail(String(localized: "Could not prepare: \(session.note)"), inApp: String(localized: "Could not prepare (the reason is below)"))
                return false
            }
        }
        if !session.muse.connected {
            session.muse.connect()
            guard await awaitMuse() else { return false }
        }
        automaticStartup = false
        return !Task.isCancelled
    }

    private func textTurn(message: String, shortcut: TalkRoute?) async -> Bool {
        let fromShortcut = shortcut != nil
        defer { automaticStartup = false }
        if shortcut == .foreground {
            guard await until(5, { UIApplication.shared.applicationState == .active }), !Task.isCancelled else { return false }
            await FinishNotifier.shared.askIfNeeded()
        }
        guard !Task.isCancelled else { return false }
        // Live Activity is optional for text turns (slim builds omit WidgetExtension).
        if activity.begin() { activity.show(.preparing) }
        guard await prepareSessionAndMuse(shortcut: shortcut) else { return false }
        guard preparedHere, session.muse.connected else {
            fail(String(localized: "Preparation ran out. Press again."))
            return false
        }
        change(.sending)
        let outcome = await session.muse.textTurn(
            message: message,
            onReply: { [weak self] text in
                guard let self, self.task?.isCancelled == false else { return }
                self.session.workSignal.replied(text)
                self.change(.answering)
                self.reply = self.reply.isEmpty ? text : self.reply + "\n" + text
            })
        if fromShortcut { IntentTrace.note("chat response=\(!reply.isEmpty)") }
        switch outcome {
        case .replied:
            status = String(localized: "Muse answered")
            return false
        case .noReply:
            status = String(localized: "No reply from Muse (the work may still be going on)")
            return true
        case .failed(let why):
            fail(why)
            return false
        }
    }

    #if DEBUG
    /// Device tests: a recorded note goes to Muse as if it had just been said (no preparation, no microphone).
    func debugTurn(_ samples: [Int16]) async -> String {
        if !session.muse.connected {
            session.muse.connect()
            guard await until(20, { self.session.muse.connected }) else {
                return "muse-not-connected \(session.muse.status) vms=\(museVMsSeen.joined(separator: ",")) proxy=\(museHandshakeProxyStatus)"
            }
        }
        reply = ""
        let outcome = await session.muse.voiceTurn(pcm16k: samples, onHeard: { [weak self] in self?.heard = $0 },
                                                   onReply: { [weak self] text in
            self?.session.workSignal.replied(text)
            self?.reply += text
            self?.speaker.say(text)
        })
        return "\(outcome) heard=\(heard.count)chars reply=\(reply) events=\(museVoiceEventsSeen.joined(separator: ","))"
    }
    #endif

    private func awaitMuse() async -> Bool {
        if session.muse.connected { return !Task.isCancelled }
        status = String(localized: "Connecting to Muse")
        guard await until(20, { self.session.muse.connected }) else {
            if !Task.isCancelled { fail(String(localized: "Cannot connect to Muse: \(session.muse.status)")) }
            return false
        }
        return !Task.isCancelled
    }

    private func until(_ seconds: Double, _ condition: () -> Bool) async -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while !condition() {
            guard Date() < end, !Task.isCancelled else { return false }
            try? await Task.sleep(for: .milliseconds(200))
        }
        return true
    }
}

#endif
