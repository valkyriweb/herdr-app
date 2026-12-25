"""Add passive byte taps to two disposable runner builds, never to the core."""
import os
from pathlib import Path

assert os.environ['RUNNER_ENVIRONMENT'] == 'github-hosted'
assert os.environ['GITHUB_REF'] == 'refs/heads/test/hidden-remote-live-ssh'


def insert(path, anchor, code):
    file = Path('src') / path
    source = file.read_text()
    assert source.count(anchor) == 1, (path, anchor)
    file.write_text(source.replace(anchor, code + '\n' + anchor))


# Only DATA payloads. Keep scratch streams in the sandbox, not the artifact.
insert('hc.rs', '    Some((channel, h[4], payload))', '''
    if channel != 0 && h[4] == DATA {
        crate::trace_bytes("wire", channel, &payload);
    }''')
insert('terminal.rs', '                g.channel = Some(attached.channel);', '''
                if self.address.starts_with("box/") {
                    crate::trace_bytes("view", attached.channel,
                        format!("{} {} {}\\n", self.address, g.vt.cols, g.vt.rows).as_bytes());
                }''')
insert('terminal.rs', '                        g.vt.write(&bytes);', '''
                        if let Some(ch) = g.channel {
                            crate::trace_bytes("feed", ch, &bytes);
                        }''')
# Vt::write hands the same immutable slice to Ghostty. The offline probe below
# additionally feeds a fresh emulator without the reader, window or clipboard.
assert 'ghostty_terminal_vt_write(self.term, bytes.as_ptr(), bytes.len())' in Path('src/vt.rs').read_text()
insert('main.rs', 'fn main() {', '''
fn trace_bytes(stage: &str, channel: u32, bytes: &[u8]) {
    use std::io::Write;
    if let Some(dir) = std::env::var_os("REPLAY_SCRATCH") {
        let path = std::path::PathBuf::from(dir).join(format!("{stage}-{channel}"));
        std::fs::OpenOptions::new().create(true).append(true).open(path).unwrap().write_all(bytes).unwrap();
    }
}''')
insert('main.rs', '    let args: Vec<String> = std::env::args().collect();', '''
    if std::env::args().nth(1).as_deref() == Some("probe-vt") {
        use std::io::Read;
        let mut input = Vec::new();
        std::io::stdin().read_to_end(&mut input).unwrap();
        let mut dims = std::env::args().skip(2).map(|v| v.parse::<u16>().unwrap());
        let mut vt = vt::Vt::new(dims.next().unwrap(), dims.next().unwrap());
        vt.write(&input);
        vt.select_all();
        print!("{}", vt.selection_text().unwrap_or_default());
        return;
    }''')
