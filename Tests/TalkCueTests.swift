import Foundation

let phases: [TalkPhase] = [.idle, .preparing, .listening, .sending, .thinking, .answering]
for phase in phases {
    expect(!phase.banner(inBackground: false), "no banner inside the app")
    // Only "speak now" interrupts another app: a banner while Muse works the screen would land in what it reads and clicks.
    expectEqual(phase.banner(inBackground: true), phase == .listening)
    if phase != .idle {
        let sending = phase == .listening
        expectEqual(AgentPress.on(phase, ready: true, pilotAtWork: false), sending ? .send : .stop)
        // A press ends the conversation; what Muse already does on the phone may go on, so no promise to stop it.
        expect(phase.hint.contains(sending ? "send" : "end the conversation"), phase.hint)
        expect(Catalog.japanese(phase.hint)?.contains(sending ? "送信" : "会話をやめ") == true, phase.hint)
        expect(!phase.hint.lowercased().contains("stop") && Catalog.japanese(phase.hint)?.contains("停止") == false, phase.hint)
    }
}
for phase in phases {
    // The talk screen in the app has its own buttons; there is nothing to "press again" on it.
    let detail = phase.inAppDetail(phase.hint)
    expect(!detail.contains("Press again"), detail)
    expect(Catalog.japanese(detail)?.contains("もう一度押す") == false, detail)
    // The talk screen's button ("End") by its name in each language.
    if phase != .idle && phase != .listening {
        expect(detail.contains("“End”"), detail)
        expect(Catalog.japanese(detail)?.contains("「\(Catalog.japanese("End") ?? "-")」") == true, detail)
    }
    expectEqual(phase.inAppDetail("Could not catch your voice."), "Could not catch your voice.")
}
expect(TalkPhase.listening.inAppDetail(TalkPhase.listening.hint).contains("it is sent"))
for (phase, english, japanese) in [(TalkPhase.listening, "Speak now", "話してください"), (.preparing, "Getting ready", "準備中"),
                                   (.sending, "Sending to Muse", "送信中"), (.thinking, "Thinking", "考えています"),
                                   (.answering, "Answering", "答えています")] {
    expectEqual(phase.title, english)
    expectEqual(Catalog.japanese(phase.title), japanese)
}
expectEqual(TalkPhase.sending.afterTranscript, .thinking)
expectEqual(TalkPhase.answering.afterTranscript, .answering)
expectEqual(TalkPhase.thinking.afterTranscript, .thinking)
expectEqual(TalkPhase.idle.afterTranscript, .idle)
expectEqual(AgentFace.at(0, phase: .thinking, ready: true, speaking: false, level: 0).mood, .thinking)
for enabled in [true, false] {
    for ready in [true, false] {
        for active in [true, false] {
            let route = TalkRoute.start(canControl: ready, enabled: enabled, activityActive: active)
            expectEqual(route, !enabled ? .unavailable : !ready ? .foreground : active ? .control : .unavailable)
        }
    }
}
expectEqual(TalkRoute.startText(canControl: true), .control)
expectEqual(TalkRoute.startText(canControl: false), .foreground)
expectEqual(TalkPhase.listening.meter(0.0), 0)
expectEqual(TalkPhase.listening.meter(1.2), 4)
expectEqual(TalkPhase.thinking.meter(0.9), 0)
for shortcut in [true, false] {
    for foreground in [true, false] {
        for micHeld in [true, false] {
            expect(TalkRoute.canRecord(shortcut: shortcut, foreground: foreground, live: true, micHeld: micHeld), "live")
            // The floating agent's button over another app: no Live Activity can start there, but its microphone is open.
            expectEqual(TalkRoute.canRecord(shortcut: shortcut, foreground: foreground, live: false, micHeld: micHeld),
                        !shortcut && (foreground || micHeld))
        }
    }
}
finish("TalkCueTests")
