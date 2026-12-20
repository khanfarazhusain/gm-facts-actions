"""Engine facts for chess games.
Usage: python facts.py START_GID END_GID   (e.g. python facts.py 1 200)
Resume: skips games whose facts/gXXXXX.json exists. Failures logged to failed.txt.
"""
import os, sys, re, json, subprocess, time, traceback
from multiprocessing import Pool
import chess
import chess.pgn

ROOT = os.path.dirname(os.path.abspath(__file__))
SF = os.environ['STOCKFISH']
FACTS = os.path.join(ROOT, 'facts')
os.makedirs(FACTS, exist_ok=True)

NODES1 = int(os.environ.get('NODES1', 300000))
NODES2 = int(os.environ.get('NODES2', 3000000))
MATE = 30000
VAL = {chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 330, chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}

# ---------- Stockfish wrapper ----------
class Engine:
    def __init__(self):
        self.p = subprocess.Popen([SF], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1, encoding='utf-8', errors='replace')
        self.cmd('uci')
        while True:
            l = self.p.stdout.readline()
            if l.startswith('uciok'):
                break
        self.cmd('setoption name Threads value 1')
        self.cmd('setoption name Hash value 64')
        self.cmd('isready')
        while self.p.stdout.readline().strip() != 'readyok':
            pass

    def cmd(self, s):
        self.p.stdin.write(s + '\n')
        self.p.stdin.flush()

    def analyze(self, board, nodes, multipv=1):
        self.cmd('setoption name MultiPV value %d' % multipv)
        self.cmd('position fen ' + board.fen())
        self.cmd('go nodes %d' % nodes)
        lines = {}
        best = None
        while True:
            l = self.p.stdout.readline()
            if not l:
                break
            if l.startswith('info ') and ' score ' in l and ' pv ' in l:
                m = re.search(r'multipv (\d+)', l)
                k = int(m.group(1)) if m else 1
                sm = re.search(r'score (cp|mate) (-?\d+)', l)
                pm = re.search(r' pv (.+)$', l)
                if not sm or not pm:
                    continue
                typ, val = sm.group(1), int(sm.group(2))
                if typ == 'cp':
                    sc = val
                else:
                    sc = (MATE - abs(val) * 10) * (1 if val > 0 else -1)
                    if val == 0:
                        sc = MATE
                # score is from side to move POV; convert to white POV
                if board.turn == chess.WHITE:
                    wsc = sc
                else:
                    wsc = -sc
                lines[k] = {'score_stm': sc, 'score_white': wsc, 'pv_uci': pm.group(1).split()}
            elif l.startswith('bestmove'):
                best = l.split()[1]
                break
        out = []
        for k in sorted(lines):
            ln = lines[k]
            b = board.copy()
            sans = []
            legal = True
            for u in ln['pv_uci'][:12]:
                try:
                    mv = chess.Move.from_uci(u)
                    if mv not in b.legal_moves:
                        legal = False
                        break
                    sans.append(b.san(mv))
                    b.push(mv)
                except Exception:
                    legal = False
                    break
            if not legal:
                continue
            out.append({'score_white': ln['score_white'], 'score_stm': ln['score_stm'],
                        'best_uci': ln['pv_uci'][0], 'pv_uci': ln['pv_uci'], 'pv_san': sans})
        if not out and best:
            out.append({'score_white': 0, 'score_stm': 0, 'best_uci': best, 'pv_uci': [best], 'pv_san': []})
        return out

    def close(self):
        try:
            self.cmd('quit')
        except Exception:
            pass


# ---------- Pawn structure ----------
FILES = 'abcdefgh'
def sq_name(sq):
    return chess.square_name(sq)

def pawn_structure(board):
    res = {'white': {}, 'black': {}}
    for color in (chess.WHITE, chess.BLACK):
        mine = board.pieces(chess.PAWN, color)
        theirs = board.pieces(chess.PAWN, not color)
        my_files = {}
        for sq in mine:
            my_files.setdefault(chess.square_file(sq), []).append(chess.square_rank(sq))
        th_files = {}
        for sq in theirs:
            th_files.setdefault(chess.square_file(sq), []).append(chess.square_rank(sq))
        iso, dbl, passed, back, chains, support = [], [], [], [], [], []
        for sq in sorted(mine):
            f, r = chess.square_file(sq), chess.square_rank(sq)
            adj = [ff for ff in (f - 1, f + 1) if 0 <= ff < 8]
            if not any(ff in my_files for ff in adj):
                iso.append(sq_name(sq))
            # passed
            if color == chess.WHITE:
                ahead = [x for x in theirs if chess.square_rank(x) > r and abs(chess.square_file(x) - f) <= 1]
            else:
                ahead = [x for x in theirs if chess.square_rank(x) < r and abs(chess.square_file(x) - f) <= 1]
            if not ahead:
                passed.append(sq_name(sq))
            # supported (chain): friendly pawn diagonally behind
            if color == chess.WHITE:
                sup = [chess.square(f + df, r - 1) for df in (-1, 1)
                       if 0 <= f + df < 8 and r - 1 >= 0 and chess.square(f + df, r - 1) in mine]
            else:
                sup = [chess.square(f + df, r + 1) for df in (-1, 1)
                       if 0 <= f + df < 8 and r + 1 < 8 and chess.square(f + df, r + 1) in mine]
            if sup:
                support.append(sq_name(sq) + '<-' + ','.join(sq_name(x) for x in sup))
                chains.append(sq_name(sq))
            # backward: not isolated, no friendly pawn on adjacent file at same or behind rank,
            # and the square in front is controlled by an enemy pawn
            has_adj_behind = False
            for ff in adj:
                for r2 in my_files.get(ff, []):
                    if (color == chess.WHITE and r2 <= r) or (color == chess.BLACK and r2 >= r):
                        has_adj_behind = True
            if not has_adj_behind and any(ff in my_files for ff in adj):
                front_r = r + 1 if color == chess.WHITE else r - 1
                if 0 <= front_r < 8:
                    front = chess.square(f, front_r)
                    attackers = board.attackers(not color, front)
                    if any(p in theirs for p in attackers):
                        back.append(sq_name(sq))
        for f, rs in my_files.items():
            if len(rs) > 1:
                dbl.extend(sq_name(chess.square(f, r)) for r in rs)
        open_files = []
        semi = []
        w_pawn_files = {chess.square_file(x) for x in board.pieces(chess.PAWN, chess.WHITE)}
        b_pawn_files = {chess.square_file(x) for x in board.pieces(chess.PAWN, chess.BLACK)}
        for f in range(8):
            if f not in w_pawn_files and f not in b_pawn_files:
                open_files.append(FILES[f])
            elif (color == chess.WHITE and f not in w_pawn_files) or (color == chess.BLACK and f not in b_pawn_files):
                semi.append(FILES[f])
        wq = sum(1 for x in mine if chess.square_file(x) <= 2)
        wk = sum(1 for x in mine if chess.square_file(x) >= 5)
        # count opponent on wings for majority statement
        key = 'white' if color == chess.WHITE else 'black'
        res[key] = {
            'isolated': sorted(iso),
            'doubled': sorted(set(dbl)),
            'passed': sorted(passed),
            'backward': sorted(back),
            'chains': sorted(chains),
            'chain_links': sorted(support),
            'open_files': open_files,
            'semi_open_files': sorted(semi),
            'wing_counts': {'queenside_a_c': wq, 'kingside_f_h': wk, 'pawns_total': len(mine)},
            'pawns': [sq_name(x) for x in sorted(mine)],
        }
    return res

def iso_ok(iso, name):
    return name in iso


# ---------- Tag detection ----------
def material_side(board, color):
    s = 0
    for pt, v in VAL.items():
        s += len(board.pieces(pt, color)) * v
    return s

def attackers_of(board, sq, color):
    return board.attackers(color, sq)

def is_pinned_after(board, piece_sq):
    """Is enemy piece on piece_sq pinned (to king or higher piece) by side to move?"""
    color = board.color_at(piece_sq)
    if color is None:
        return False
    them = not color
    ksq = board.king(color)
    for a in board.attackers(them, piece_sq):
        ptype = board.piece_type_at(a)
        if ptype in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            # ray beyond piece
            direction = chess.square_file(piece_sq) - chess.square_file(a), chess.square_rank(piece_sq) - chess.square_rank(a)
            dx = (direction[0] > 0) - (direction[0] < 0)
            dy = (direction[1] > 0) - (direction[1] < 0)
            f = chess.square_file(piece_sq) + dx
            r = chess.square_rank(piece_sq) + dy
            while 0 <= f < 8 and 0 <= r < 8:
                s = chess.square(f, r)
                pc = board.piece_at(s)
                if pc:
                    if pc.color == color and (s == ksq or VAL[pc.piece_type] > VAL[board.piece_type_at(piece_sq)]):
                        return True
                    break
                f += dx
                r += dy
    return False

def detect_tags(before, after, move, ev_before, ev_after, loss, best_uci, ply):
    tags = []
    mover = before.turn
    them = not mover
    pt = before.piece_type_at(move.from_square)
    captured = before.piece_type_at(move.to_square) if before.is_capture(move) else None
    # promotion
    if move.promotion:
        tags.append('promotion')
    # check / double check
    gives_check = after.is_check()
    if gives_check:
        chk_attackers = [s for s in chess.SQUARES if after.piece_at(s) and after.piece_at(s).color == mover
                         and after.is_attacked_by(mover, after.king(them)) and False]
        # count mover pieces attacking enemy king
        ek = after.king(them)
        att = after.attackers(mover, ek)
        if len(att) >= 2:
            tags.append('double-check')
        if ek is not None and chess.square_rank(ek) in (0, 7) and ev_after * (1 if mover == chess.WHITE else -1) > 400:
            tags.append('back-rank')
        if ev_after * (1 if mover == chess.WHITE else -1) > 500:
            tags.append('mating-attack')
    # sacrifice: moved piece of value >= knight lands where a cheaper enemy piece can take it
    dest = move.to_square
    _pa = after.piece_at(dest)
    if _pa and _pa.color == mover and _pa.piece_type >= chess.KNIGHT:
        att_them = [after.piece_at(x) for x in after.attackers(them, dest)]
        att_them = [q for q in att_them if q is not None]
        if att_them:
            lowest = min(VAL[q.piece_type] for q in att_them)
            if lowest < VAL[_pa.piece_type]:
                tags.append('sacrifice')
    # fork: moved piece (or after-position) attacks >= 2 valuable enemy pieces
    dest = move.to_square
    p_after = after.piece_at(dest)
    if p_after and p_after.color == mover:
        attacked = []
        for sq in after.attacks(dest):
            q = after.piece_at(sq)
            if q and q.color == them and (q.piece_type != chess.PAWN or VAL[p_after.piece_type] <= 100):
                attacked.append((sq, q))
        high = [x for x in attacked if VAL[x[1].piece_type] >= 300]
        if len(high) >= 2 and (p_after.piece_type in (chess.PAWN, chess.KNIGHT) or
                any(VAL[q.piece_type] > VAL[p_after.piece_type] or not after.is_attacked_by(them, sq2) for sq2, q in high)):
            tags.append('fork')
    # pin / skewer: moved piece (or a line it vacated) creates the pin/skewer
    from_sq = move.from_square
    for sq in chess.SQUARES:
        q = after.piece_at(sq)
        if q and q.color == them and q.piece_type != chess.KING and is_pinned_after(after, sq):
            for a in after.attackers(mover, sq):
                if a == dest or (before.piece_at(from_sq) and on_between(a, from_sq, sq)) or \
                   (a == from_sq):
                    # was it already pinned before the move?
                    if not (before.piece_at(sq) and is_pinned_after(before, sq) and a != dest and a != from_sq):
                        tags.append('pin')
                        break
        if 'pin' in tags:
            break
    # skewer: moved piece attacks an enemy piece with a more valuable enemy piece behind it
    p_after2 = after.piece_at(dest)
    if p_after2 and p_after2.color == mover and p_after2.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        for dsq in after.attacks(dest):
            t = after.piece_at(dsq)
            if t and t.color == them and t.piece_type != chess.KING:
                df = chess.square_file(dsq) - chess.square_file(dest)
                dr = chess.square_rank(dsq) - chess.square_rank(dest)
                dx = (df > 0) - (df < 0)
                dy = (dr > 0) - (dr < 0)
                if dx == 0 or dy == 0 or abs(df) == abs(dr):
                    f, r = chess.square_file(dsq) + dx, chess.square_rank(dsq) + dy
                    while 0 <= f < 8 and 0 <= r < 8:
                        s2 = chess.square(f, r)
                        q2 = after.piece_at(s2)
                        if q2:
                            if q2.color == them and (q2.piece_type == chess.KING or VAL[q2.piece_type] > VAL[t.piece_type]):
                                tags.append('skewer')
                            break
                        f += dx
                        r += dy
            if 'skewer' in tags:
                break
    # discovered attack / clearance: move vacates a line and a friendly slider now attacks valuable piece
    if p_after and chess.square_file(dest) != chess.square_file(move.from_square) or p_after:
        for a in after.attackers(mover, dest):
            if a == dest or a == move.from_square:
                continue
            # a slider that now attacks a piece through the vacated square
            ap = after.piece_at(a)
            if ap and ap.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN):
                for tgt in after.attacks(a):
                    t = after.piece_at(tgt)
                    if t and t.color == them and VAL[t.piece_type] >= 300 and tgt != dest:
                        if on_between(a, move.from_square, tgt):
                            tags.append('discovered-attack')
                            break
    # remove-defender: captured piece defended another enemy piece now attacked
    if captured is not None:
        # was the captured piece defending something that mover attacks?
        b2 = before.copy()
        # pieces attacked by mover after capture vs before
        for tgt in after.attacks(dest):
            t = after.piece_at(tgt)
            if t and t.color == them and VAL[t.piece_type] >= 300:
                if before.is_attacked_by(them, tgt) and not after.is_attacked_by(them, tgt):
                    tags.append('remove-defender')
                    break
    # trapped piece: after move enemy piece attacked and has no safe square
    if p_after and VAL[p_after.piece_type] >= 300:
        pass
    # exchange / capture
    if captured is not None:
        if pt and captured and abs(VAL.get(pt, 0) - VAL.get(captured, 0)) <= 100 and VAL.get(captured, 0) >= 300 and VAL.get(pt, 0) >= 300:
            tags.append('exchange')
        elif pt == chess.PAWN and VAL.get(captured, 0) >= 300:
            pass
        elif VAL.get(captured, 0) == VAL.get(pt, 0) and VAL.get(captured, 0) >= 100:
            tags.append('exchange')
    # zwischenzug: check/capture/strong threat when side was under threat? simple: gives check with capture or check while own piece attacked
    if gives_check and before.is_attacked_by(them, move.from_square):
        pass
    # pawn moves: structure tags
    if pt == chess.PAWN or (pt is None and before.piece_at(move.from_square) and before.piece_at(move.from_square).piece_type == chess.PAWN):
        # break: pawn move that attacks enemy pawn
        attacked_pawn = any(after.piece_at(s) and after.piece_at(s).color == them and after.piece_at(s).piece_type == chess.PAWN
                            for s in after.attacks(dest) if after.piece_at(s))
        if attacked_pawn:
            tags.append('pawn-break')
        st = pawn_structure(after)['white' if mover == chess.WHITE else 'black']
        if st['passed'] and sq_name(dest) in st['passed']:
            tags.append('passed-pawn')
        if st['doubled']:
            tags.append('doubled-pawns')
        if st['isolated']:
            tags.append('isolated-pawn')
        if st['backward']:
            tags.append('backward-pawn')
        if st['chain_links']:
            tags.append('pawn-chain')
        wc = st['wing_counts']
        opp = pawn_structure(after)['black' if mover == chess.WHITE else 'white']['wing_counts']
        if wc['queenside_a_c'] > opp['queenside_a_c'] or wc['kingside_f_h'] > opp['kingside_f_h']:
            tags.append('pawn-majority')
        if (wc['queenside_a_c'] < opp['queenside_a_c'] and wc['kingside_f_h'] > opp['kingside_f_h']) or \
           (wc['kingside_f_h'] < opp['kingside_f_h'] and wc['queenside_a_c'] > opp['queenside_a_c']):
            tags.append('minority-attack')
    # piece tags
    if p_after and p_after.color == mover:
        if p_after.piece_type == chess.KNIGHT and not after.is_attacked_by(them, dest) or (p_after.piece_type == chess.KNIGHT and False):
            pass
        if p_after.piece_type in (chess.KNIGHT, chess.BISHOP):
            # outpost: defended by own pawn and no enemy pawn can attack it
            own_pawn_def = any(after.piece_at(a) and after.piece_at(a).piece_type == chess.PAWN for a in after.attackers(mover, dest))
            enemy_pawn_attack = False
            for ff in range(8):
                for rr in range(8):
                    s2 = chess.square(ff, rr)
                    q = after.piece_at(s2)
                    if q and q.color == them and q.piece_type == chess.PAWN:
                        if dest in after.attacks(s2):
                            enemy_pawn_attack = True
            if own_pawn_def and not enemy_pawn_attack:
                tags.append('outpost')
        if p_after.piece_type in (chess.ROOK, chess.QUEEN) and chess.square_file(dest) in pawn_structure(after)['white' if mover == chess.WHITE else 'black']['open_files']:
            tags.append('open-file')
        if p_after.piece_type in (chess.ROOK, chess.QUEEN) and chess.square_rank(dest) == (6 if mover == chess.WHITE else 1):
            tags.append('seventh-rank')
        if p_after.piece_type == chess.KING or (pt == chess.KING and abs(chess.square_file(move.to_square) - chess.square_file(move.from_square)) == 2):
            tags.append('king-safety')
    if before.piece_type_at(move.from_square) == chess.KING and abs(chess.square_file(move.to_square) - chess.square_file(move.from_square)) == 2:
        if 'king-safety' not in tags:
            tags.append('king-safety')
    # bishop pair gained by capture of enemy bishop
    if captured == chess.BISHOP:
        if len(after.pieces(chess.BISHOP, mover)) >= 2 and len(before.pieces(chess.BISHOP, mover)) < 2:
            tags.append('bishop-pair')
    # clean
    valid = {'fork','pin','skewer','discovered-attack','double-check','deflection','decoy','remove-defender',
             'overload','interference','clearance','zwischenzug','x-ray','trapped-piece','sacrifice','back-rank',
             'mating-attack','promotion','isolated-pawn','doubled-pawns','passed-pawn','backward-pawn','pawn-chain',
             'pawn-majority','minority-attack','open-file','outpost','weak-square','bishop-pair','good-bad-bishop',
             'seventh-rank','king-safety','piece-activity','prophylaxis','exchange','zugzwang','opposition'}
    seen = []
    for t in tags:
        if t in valid and t not in seen:
            seen.append(t)
    return seen

def sq_defended(board, sq, color):
    return board.attackers(color, sq)

def on_between(a, mid, b):
    # is mid strictly on a line between a and b
    af, ar = chess.square_file(a), chess.square_rank(a)
    bf, br = chess.square_file(b), chess.square_rank(b)
    mf, mr = chess.square_file(mid), chess.square_rank(mid)
    df1, dr1 = bf - af, br - ar
    df2, dr2 = mf - af, mr - ar
    if df1 == 0 and dr1 == 0:
        return False
    if df1 * dr2 - dr1 * df2 != 0:
        return False
    dot = df1 * df2 + dr1 * dr2
    if dot <= 0:
        return False
    return dot < df1 * df1 + dr1 * dr1

def eval_for_side(ev_white, color):
    return ev_white if color == chess.WHITE else -ev_white

def classify(before, move, loss, tags, ev_before_side, ply, opening_ply, pieces):
    if ply == opening_ply:
        return 'opening'
    if 'promotion' in tags or 'mating-attack' in tags or 'fork' in tags or 'sacrifice' in tags or 'double-check' in tags or 'back-rank' in tags:
        return 'tactic'
    if loss >= 120:
        return 'mistake'
    if pieces <= 12:
        return 'endgame'
    if any(t in tags for t in ('isolated-pawn','doubled-pawns','passed-pawn','pawn-break','pawn-chain','backward-pawn','pawn-majority','minority-attack','open-file','outpost')):
        return 'structure'
    if any(t in tags for t in ('fork','pin','skewer','discovered-attack','remove-defender','exchange')):
        return 'tactic'
    return 'plan'


# ---------- Game processing ----------
def get_game(gid):
    for fn in sorted(os.listdir(ROOT)):
        if re.match(r'games_\d+\.pgn$', fn):
            with open(os.path.join(ROOT, fn), encoding='utf-8') as fh:
                while True:
                    game = chess.pgn.read_game(fh)
                    if game is None:
                        break
                    if game.headers.get('GameId') == gid:
                        return game
    return None

def process(gid):
    out_path = os.path.join(FACTS, gid + '.json')
    if os.path.exists(out_path):
        return (gid, 'skip', 0)
    t0 = time.time()
    try:
        game = get_game(gid)
        if game is None:
            return (gid, 'missing', 0)
        board = game.board()
        moves = []
        for mv in game.mainline_moves():
            moves.append((mv, board.san(mv), board.fen()))
            board.push(mv)
        nplies = len(moves)
        hdr = game.headers
        # opening ply from chess-openings longest match
        opening_ply = min(16, nplies)
        try:
            rows = []
            import csv, glob
            for f in sorted(glob.glob(os.path.join(ROOT, 'chess-openings', '[a-e].tsv'))):
                with open(f, encoding='utf-8') as fh:
                    for r in csv.DictReader(fh, delimiter='\t'):
                        toks = re.sub(r'\d+\.(\.\.)?', ' ', r['pgn']).split()
                        if toks:
                            rows.append((tuple(toks), r['eco'], r['name']))
            sans = [m[1] for m in moves]
            best_len = 0
            for omoves, eco, name in rows:
                if len(omoves) > best_len and len(omoves) <= nplies and tuple(sans[:len(omoves)]) == omoves:
                    best_len = len(omoves)
            if best_len >= 2:
                opening_ply = best_len
        except Exception:
            opening_ply = min(8, nplies)

        eng = Engine()
        # positions k = opening_ply .. nplies (position after k plies). We need before/after for moves
        # move m (1-based) goes from pos(m-1) to pos(m). Analyze positions k = opening_ply .. nplies-1;
        # terminal position gets result eval.
        evals = {}   # ply -> dict eval_white, best_san, line
        for k in range(opening_ply, nplies):
            b = chess.Board(moves[k][2]) if k < nplies else chess.Board(moves[-1][2])
            lines = eng.analyze(b, NODES1, 1)
            l = lines[0]
            evals[k] = {'ply': k, 'eval': l['score_white'], 'best_uci': l['best_uci'],
                        'best': b.san(chess.Move.from_uci(l['best_uci'])) if l['best_uci'] in [m.uci() for m in b.legal_moves] else '',
                        'line': l['pv_san'][:4]}
        # terminal eval
        b_end = chess.Board(moves[-1][2])
        res = hdr.get('Result', '*')
        if b_end.is_checkmate():
            end_eval = -MATE if b_end.turn == chess.WHITE else MATE
        else:
            end_eval = 0
        evals[nplies] = {'ply': nplies, 'eval': end_eval, 'best_uci': '', 'best': '', 'line': []}

        # candidates for moments: moves m = opening_ply+1 .. nplies (1-based ply of played move = m)
        # for move m: before pos = m-1, after pos = m
        cands = []
        for m in range(opening_ply + 1, nplies + 1):
            mv, san, fen_before = moves[m - 1]
            if m - 1 not in evals:
                continue
            eb = evals[m - 1]['eval']
            ea = evals[m]['eval']
            color = chess.WHITE if (m - 1) % 2 == 0 else chess.BLACK
            before = chess.Board(fen_before)
            after = before.copy()
            after.push(mv)
            best_uci = evals[m - 1]['best_uci']
            best_san = evals[m - 1]['best']
            loss = eval_for_side(eb - ea, color)  # positive = loss for mover
            swing = abs(ea - eb)
            tags = detect_tags(before, after, mv, eb, ea, loss, best_uci, m)
            pieces = chess.popcount(after.occupied)
            typ = classify(before, mv, loss, tags, eval_for_side(eb, color), m, opening_ply, pieces)
            # score for selection
            score = 0.0
            if m == opening_ply:
                score += 9
            if swing >= 60:
                score += 4 + swing / 80.0
            if swing >= 150:
                score += 4
            if loss >= 100:
                score += 5
            if loss >= 250:
                score += 5
            if loss <= 15 and swing >= 60:
                score += 2
            if 'sacrifice' in tags:
                score += 5
            if mv.promotion:
                score += 8
            if 'fork' in tags or 'double-check' in tags or 'back-rank' in tags:
                score += 4
            if 'pawn-break' in tags:
                score += 3
            if 'passed-pawn' in tags:
                score += 3
            if 'mating-attack' in tags:
                score += 6
            if 'exchange' in tags:
                score += 2
            if swing >= 60 and (eb > 0) != (ea > 0) and min(abs(eb), abs(ea)) < 400:
                score += 3
            # book move / opening boundary
            if m == opening_ply + 1:
                score += 2
            cands.append({'ply': m, 'move': san, 'fen': fen_before, 'uci': mv.uci(),
                          'before': eb, 'after': ea, 'loss': loss, 'swing': swing,
                          'tags': tags, 'type': typ, 'score': score, 'orig_idx': m - 1})
        # select 6-15
        chosen = []
        cands_sorted = sorted(cands, key=lambda c: -c['score'])
        must = []
        # last book move
        for c in cands:
            if c['ply'] == opening_ply:
                must.append(c)
        # decisive: max swing
        if cands:
            dec = max(cands, key=lambda c: (c['swing'], -c['ply']))
            must.append(dec)
        for c in must:
            if c not in chosen:
                chosen.append(c)
        for c in cands_sorted:
            if len(chosen) >= 15:
                break
            if c not in chosen and c['score'] > 0:
                chosen.append(c)
        # fill up to 6 with highest swing/loss
        if len(chosen) < 6:
            for c in sorted(cands, key=lambda c: -c['swing']):
                if len(chosen) >= 6:
                    break
                if c not in chosen:
                    chosen.append(c)
        chosen.sort(key=lambda c: c['ply'])
        chosen = chosen[:15]

        # Pass 2: MultiPV 3, 3M nodes before; after line 3M
        moments = []
        quiz_candidates = []
        for c in chosen:
            m = c['ply']
            before = chess.Board(c['fen'])
            after = before.copy()
            mv = chess.Move.from_uci(c['uci'])
            after.push(mv)
            lines_b = eng.analyze(before, NODES2, 3)
            lines_a = eng.analyze(after, NODES2, 1)
            color = chess.WHITE if (m - 1) % 2 == 0 else chess.BLACK
            l0 = lines_b[0]
            best_uci = l0['best_uci']
            best_san = before.san(chess.Move.from_uci(best_uci)) if best_uci in [x.uci() for x in before.legal_moves] else ''
            second_san = ''
            gap = 0
            if len(lines_b) > 1:
                second_u = lines_b[1]['best_uci']
                try:
                    second_san = before.san(chess.Move.from_uci(second_u))
                except Exception:
                    second_san = ''
                gap = eval_for_side(l0['score_stm'] - lines_b[1]['score_stm'], color)
            else:
                gap = 999
            eb = l0['score_white']
            ea = lines_a[0]['score_white'] if lines_a and lines_a[0]['pv_san'] else c['after']
            line_after = lines_a[0]['pv_san'][:4] if lines_a else []
            loss = eval_for_side(eb - ea, color)
            played_best = (mv.uci() == best_uci) or loss <= 20
            tags = detect_tags(before, after, mv, eb, ea, loss, best_uci, m)
            pieces = chess.popcount(after.occupied)
            typ = classify(before, mv, loss, tags, eval_for_side(eb, color), m, opening_ply, pieces)
            mom = {
                'ply': m, 'move': c['move'], 'uci': mv.uci(),
                'eval_before': eb, 'eval_after': ea, 'loss': loss,
                'best': best_san, 'best_uci': best_uci, 'second_best': second_san, 'gap': gap,
                'line': line_after, 'tags': tags, 'type': typ, 'fen': c['fen'],
            }
            moments.append(mom)
            if played_best and loss <= 20 and gap >= 60:
                quiz_candidates.append(mom)

        # If fewer than 3 quiz plies, probe extra candidate plies (played move looks best in pass1)
        if len(quiz_candidates) < 3:
            used = {x['ply'] for x in moments}
            extra = []
            for c in cands:
                if c['ply'] in used:
                    continue
                # played move was engine best in pass1
                if (c['uci'] == evals[c['ply'] - 1]['best_uci'] or c['loss'] <= 20):
                    extra.append(c)
            extra.sort(key=lambda c: -c['swing'])
            for c in extra[:20]:
                if len(quiz_candidates) >= 5:
                    break
                m = c['ply']
                before = chess.Board(c['fen'])
                mv = chess.Move.from_uci(c['uci'])
                after = before.copy(); after.push(mv)
                lines_b = eng.analyze(before, NODES2, 3)
                if len(lines_b) < 2:
                    continue
                color = chess.WHITE if (m - 1) % 2 == 0 else chess.BLACK
                l0 = lines_b[0]
                gap = eval_for_side(l0['score_stm'] - lines_b[1]['score_stm'], color)
                best_uci = l0['best_uci']
                if mv.uci() == best_uci and (gap >= 50 or (gap >= 30 and len(quiz_candidates) < 3)):
                    lines_a = eng.analyze(after, NODES2, 1)
                    best_san = before.san(mv)
                    quiz_candidates.append({
                        'ply': m, 'move': c['move'], 'uci': mv.uci(),
                        'eval_before': l0['score_white'], 'eval_after': lines_a[0]['score_white'],
                        'loss': 0, 'best': best_san, 'best_uci': best_uci,
                        'second_best': before.san(chess.Move.from_uci(lines_b[1]['best_uci'])),
                        'gap': gap, 'line': lines_a[0]['pv_san'][:4],
                        'tags': c['tags'], 'type': c['type'], 'fen': c['fen'],
                    })
        # pick 3-5 quiz, sorted by interest (gap desc then swing)
        quiz_candidates.sort(key=lambda q: (-q['gap'], -abs(q['eval_before'] - q['eval_after'])))
        quiz = quiz_candidates[:5]
        if len(quiz) < 3:
            for q in quiz_candidates:
                if q not in quiz:
                    quiz.append(q)
                if len(quiz) >= 3:
                    break
        quiz.sort(key=lambda q: q['ply'])

        # structure at position after opening (pos opening_ply)
        b_open = chess.Board(moves[opening_ply - 1][2]) if opening_ply > 0 else chess.Board()
        structure = pawn_structure(b_open)
        structure_final = pawn_structure(b_end)

        data = {
            'id': gid, 'white': hdr.get('White', ''), 'black': hdr.get('Black', ''),
            'result': res, 'eco': hdr.get('ECO', ''), 'opening': hdr.get('Opening', ''),
            'variation': hdr.get('Variation', ''), 'event': hdr.get('Event', ''),
            'date': hdr.get('Date', ''), 'plies': nplies, 'opening_ply': opening_ply,
            'pass1': [evals[k] for k in sorted(evals)],
            'structure': structure,
            'structure_final': structure_final,
            'moments': moments,
            'quiz': quiz,
            'engine': 'Stockfish 19',
        }
        eng.close()
        tmp = out_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
        os.replace(tmp, out_path)
        return (gid, 'ok', round(time.time() - t0, 1))
    except Exception as e:
        with open(os.path.join(ROOT, 'failed.txt'), 'a', encoding='utf-8') as fh:
            fh.write('%s\t%s\t%s\n' % (gid, str(e)[:200], traceback.format_exc().replace('\n', ' | ')[:300]))
        return (gid, 'error:' + str(e)[:80], round(time.time() - t0, 1))


def gid_num(g):
    return int(g[1:])

def main():
    a = sys.argv[1:]
    if len(a) >= 2:
        start, end = int(a[0]), int(a[1])
    else:
        start, end = 1, 3
    gids = ['g%05d' % i for i in range(start, end + 1)]
    todo = [g for g in gids if not os.path.exists(os.path.join(FACTS, g + '.json'))]
    print('todo', len(todo), flush=True)
    if not todo:
        return
    workers = min(os.cpu_count(), len(todo))
    deadline = time.time() + float(os.environ.get('MAX_HOURS', 5)) * 3600
    with Pool(workers) as p:
        for res in p.imap_unordered(process, todo):
            print(res, flush=True)
            if time.time() > deadline:
                break

if __name__ == '__main__':
    main()
