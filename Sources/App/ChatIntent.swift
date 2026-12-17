#if !LAB_PAD
import AppIntents
import AudioToolbox
import Foundation
import UIKit

struct ChatWithPilotIntent: AppIntent, LiveActivityIntent {
    static let title: LocalizedStringResource = "Chat with Muse"
    static let description = IntentDescription("Sends a text instruction to Muse right on the screen you are looking at. If screen sharing is off, MuseDive prepares first.")
    // Dynamic starts in the background and keeps Open When Run out of the shortcut.
    static let supportedModes: IntentModes = .foreground(.dynamic)

    @Parameter(title: "Message", requestValueDialog: IntentDialog("What would you like Muse to do?"))
    var message: String

    @MainActor
    private static func notifyBusy(screenInUse: Bool, turnUnderWay: Bool, phase: TalkPhase) async {
        IntentTrace.note("chat busy screen=\(screenInUse) turn=\(turnUnderWay)")
        // Never drop a banner over a screen Muse is reading or tapping: play a short tone instead
        // (unless recording) and let the ongoing work's finish notification follow.
        if screenInUse {
            if WorkCue.maySound(during: phase) {
                AudioServicesPlaySystemSound(1053)
            }
            return
        }
        guard turnUnderWay else { return }
        await FinishNotifier.shared.postIfAllowedNow(
            ok: false,
            reply: String(localized: "Muse is busy right now. Try again in a moment.")
        )
    }

    @MainActor
    func perform() async throws -> some IntentResult {
        let text = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return .result() }
        UserDefaults.standard.set(true, forKey: SetupProgress.Key.roundButtonUsed)
        let session = PilotSession.shared
        let talker = session.talker
        IntentTrace.note("chat \(systemContext.currentMode.debugDescription) sharing=\(session.screen.isSharing) prepared=\(session.prepared)")
        // Only a click sent by this startup could itself hit the round button.
        if talker.sendingStartupInput { return .result() }
        if session.screenInUse || talker.turnUnderWay {
            await Self.notifyBusy(screenInUse: session.screenInUse, turnUnderWay: talker.turnUnderWay, phase: talker.state)
            return .result()
        }

        let route = TalkRoute.startText(canControl: session.canPrepareUnseen)
        IntentTrace.note("chat route=\(route)")
        if route == .foreground {
            let switching = systemContext.currentMode != .foreground
            if switching {
                try await continueInForeground(alwaysConfirm: false)
            }
            try Task.checkCancellation()
            if talker.turnUnderWay || session.screenInUse {
                await Self.notifyBusy(screenInUse: session.screenInUse, turnUnderWay: talker.turnUnderWay, phase: talker.state)
                return .result()
            }
            for _ in 0..<25 where UIApplication.shared.applicationState != .active {
                try? await Task.sleep(for: .milliseconds(200))
            }
            _ = talker.announce()
            talker.sendText(text, shortcut: route)
            return .result()
        }
        _ = talker.announce()
        talker.sendText(text, shortcut: route)
        // 20 s: wait while the session resumes or connects to Muse before returning to the current app.
        await talker.untilSending(seconds: 20)
        IntentTrace.note("chat in place state=\(talker.state.rawValue) live=\(talker.live) muse=\(session.muse.connected)")
        return .result()
    }
}
#endif
