#pragma once
// Pure decisions between native replay batches. All indices refer to the request;
// the host owns inputs, native traces and the durable queue, never Lite state.
#include "json.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <map>
#include <numeric>
#include <random>
#include <set>
#include <tuple>
#include <utility>

namespace ab_policy {
using namespace std;
using Score = array<double, 6>;
using RNG = mt19937_64;

// Output is JSON lines. Only emit numeric indices and known button tokens.
template<class T> void emit(const T &values) {
    cout << '[';
    bool first = true;
    for (auto v : values) {
        if (!first) cout << ',';
        cout << v;
        first = false;
    }
    cout << "]\n";
}

// Round robin in order of each bucket's best candidate, not map key order.
template<class Key> vector<int> diversify(vector<int> ids, Key key) {
    map<decltype(key(0)), int> seen;
    vector<vector<int>> rounds;
    for (int i : ids) {
        size_t n = seen[key(i)]++;
        if (n == rounds.size()) rounds.emplace_back();
        rounds[n].push_back(i);
    }
    ids.clear();
    for (auto &r : rounds) ids.insert(ids.end(), r.begin(), r.end());
    return ids;
}

Score merit(const JV &r) {
    const auto &p = r["phase"];
    double entry = p["entry"].num();
    if (p["entry"].isnull() && p.get("carry")) {
        // A tree can make up time after a slow intermediate crossing.
        entry = p.get("tree_hops") && !p["ld"].isnull() ? p["ld"].num()
                                                        : std::min(p["carry"].num(),p["ld"].num());
    }
    return {double(entry > 0), entry, -abs(p["drift"].num()),
            -min(50., p["distance"].isnull() ? 1000. : p["distance"].num()),
            min(3., p["ld"].num()), -r["off"].num()};
}

void rank(const string &op, const vector<JV> &rows) {
    vector<int> ids(rows.size());
    iota(ids.begin(), ids.end(), 0);
    if (op == "exports") {
        stable_sort(ids.begin(), ids.end(), [&](int a, int b){ return rows[a]["off"].n < rows[b]["off"].n; });
        emit(diversify(ids, [&](int i){ const auto &r = rows[i];
            return make_tuple(r["kind"].s, r["lead"].n, int(r["b"].n)/8); }));
    } else {
        vector<pair<double,Score>> scores;
        for (auto &r : rows) scores.emplace_back(op=="full" ? max(0.,r["finish"].num()) : 0., merit(r));
        stable_sort(ids.begin(),ids.end(),[&](int a,int b){return scores[a]>scores[b];});
        if (op=="full") ids=diversify(ids,[&](int i){return rows[i]["kind"].s;});
        emit(ids);

    }
}

// Each site is pinned. AB can propose a later site after a native replay
// has crossed the previous obstacle. The host supplies its new lower bound.
void parents(const vector<JV> &rows) {
    struct Site { int id, pivot, left, right; double survived; Score score; };
    vector<Site> pool;
    for (int i=0; i<int(rows.size()); ++i) {
        const auto &r=rows[i];
        auto add=[&](int pivot,int left,int right) {
            if (left<=pivot && pivot<right) pool.push_back({i,pivot,left,right,r["survived"].n,merit(r)});
        };
        if (r.get("left")) {
            add(r["pivot"].n,r["left"].n,r["right"].n);
            continue;
        }
        int seam=r["seam"].n, end=r["end"].n;
        auto pin=[&](int p){add(p,max(seam,p-12),min(end,p+13));};
        const auto &pivot=r["phase"]["pivot"];
        if (!pivot.isnull()) pin(pivot.n);
        if (!r["death"].isnull()) {
            int hazard=int(r["death"].n)-6;
            pin(max(seam,hazard));
            // A death often follows a bad takeoff by considerably more than 6 inputs.
            if (hazard-12 >= seam && hazard < end) pin(hazard-12);
        }
    }
    // Keep several different launch points and clocks. Prefer progress over
    // nominal lead within each positive/neutral/negative class. Give the
    // largest lead one slot even if a slower branch got further.
    auto progress=[&](const Site &s) {
        const auto &r=rows[s.id];
        int ahead=s.score[0] ? 2 : s.score[1]<0 ? 0 : 1;
        double span=min(s.survived,r["end"].n-r["shift"].n);
        return make_tuple(ahead,span,r["chain"].size(),s.score);
    };
    stable_sort(pool.begin(),pool.end(),[&](auto &a,auto &b){ return progress(a)>progress(b); });
    set<tuple<int,int,int>> seen;
    vector<Site> keep;
    for (auto &s:pool) {
        int pivot=s.pivot-int(rows[s.id]["shift"].n);
        if (seen.emplace(pivot/6,int(s.score[1]),int(rows[s.id]["first"].n)/8).second)
            keep.push_back(s);
    }
    if (keep.size()>4) {
        auto best=max_element(keep.begin(),keep.end(),[](auto &a,auto &b){return a.score<b.score;});
        if (best>=keep.begin()+4) keep[3]=*best;
        keep.resize(4);
    }
    for (auto &s:keep) emit(array<int,4>{s.id,s.pivot,s.left,s.right});
}

// A negative mask seals a command, analog row or invalid chord against edits.
inline const string order = "LRUDJCKXTYBZVG";
int mask(const string &s) {
    int m=0;
    for (char c:s) m |= 1 << order.find(c);
    return m;
}
int parse(const string &s) {
    if (s.empty() || s[0]!='1' || s.size()%2==0) return -1;
    int m=0;
    for (size_t i=1;i<s.size();i+=2) {
        auto k=order.find(s[i+1]);
        if (s[i]!=',' || k==string::npos) return -1;
        m |= 1<<k;
    }
    auto has=[&](const char *keys){return (m & mask(keys))!=0;};
    if ((has("L")&&has("R")) || (has("U")&&has("D")) || (has("C")&&!has("J")) ||
        (has("T")&&!has("X")) || (has("B")&&!has("XY"))) return -1;
    return m;
}
void timing(const JV &q, RNG &rng) {
    auto &rows=q["keys"].a;
    vector<pair<int,int>> runs;
    for (int a=0,b;a<int(rows.size());a=b) {
        b=a+1;
        while (b<int(rows.size()) && rows[b].s==rows[a].s) ++b;
        if (parse(rows[a].s)>=0) runs.emplace_back(a,b-a);
    }
    shuffle(runs.begin(),runs.end(),rng);
    constexpr int widths[]={1,2,-1,3};
    for (int k=0;k<4;++k) {
        int w=widths[(size_t(q["visit"].n)+k)%4];
        for (auto [a,n]:runs) if (n>=w) emit(array<int,2>{a,w});
    }
}

struct Edit { double score; int lane; string label; map<int,int> changes; };
void repair(const JV &q, RNG &rng) {
    // Exactly one guard row on each side, never editable, even at chapter ends.
    vector<int> rows;
    for (auto &v:q["keys"].a) rows.push_back(parse(v.s));
    int end=int(rows.size())-1, pivot=int(q["pivot"].n), limit=int(q["limit"].n);
    if (pivot<1 || pivot>=end || pivot>13 || end-pivot>13 || limit<0 || limit>256)
        throw invalid_argument("invalid pinned repair window");
    struct Lane { const char *name,*buttons,*targets; };
    const Lane lanes[]={{"jump","JKC","JK"},{"dash","XYZVTB","XZ"},{"grab","G","G"},
                        {"steer","LR","LR"},{"aim","UD","UD"}};
    vector<Edit> edits;
    vector<int> edges;
    auto random01=[&]{return generate_canonical<double,53>(rng);};
    for (auto l:lanes) {
        int lane=mask(l.buttons);
        auto value=[&](int i){return rows[i]<0 ? -1 : rows[i]&lane;};
        auto add=[&](string kind,map<int,int> patch){
            int d=25;
            for (auto [i,v]:patch) d=min(d,abs(i-pivot));
            if (kind!="hold") edges.push_back(int(edits.size()));
            edits.push_back({d+.6*patch.size()+5*random01()+(kind=="hold"?5:0),lane,
                             string(l.name)+":"+kind,std::move(patch)});
        };
        for (int a=1,b;a<end;a=b) {
            int held=value(a);
            b=a+1;
            while (b<end && value(b)==held) ++b;
            if (held<0) continue;
            for (int step:{1,-1}) {
                int start=step==1?a:b-1, last=step==1?b-1:a, neighbor=start-step;
                int other=value(neighbor);
                if (other<0 || other==held) continue;
                map<int,int> patch;
                for (int i=0;i<min(3,b-a);++i) {
                    patch[start+i*step]=other;
                    add("edge",patch);
                }
                if (held && !other && neighbor>=1 && neighbor<end && value(last+step)<=0)
                    add("slide",{{neighbor,held},{last,0}});
            }
            for (int i=a;i<b;++i) for (char c:string("-")+l.targets) {
                int target=c=='-'?0:mask(string(1,c));
                if (target==held) continue;
                map<int,int> patch;
                for (int j=i;j<min(i+3,b);++j) { patch[j]=target; add("hold",patch); }
            }
        }
    }
    vector<int> ids(edits.size());
    iota(ids.begin(),ids.end(),0);
    stable_sort(ids.begin(),ids.end(),[&](int a,int b){return edits[a].score<edits[b].score;});
    ids=diversify(ids,[&](int i){return edits[i].lane;});
    // With four parents a small budget may only sample one edit per parent.
    // Vary the starting lane and give coupled edits a chance on the first draw.
    if (!ids.empty()) {
        auto n=min<size_t>(ids.size(),5);
        rotate(ids.begin(),ids.begin()+rng()%n,ids.begin()+n);
    }
    size_t phase=rng()%4;
    set<map<int,int>> seen;
    size_t next=0;
    for (int miss=0;!ids.empty() && int(seen.size())<limit && miss<64;++miss) {
        vector<int> picks;
        if (next<ids.size() && (seen.size()+phase)%4!=3) picks.push_back(ids[next++]);
        else {
            bool pair=edges.size()>=2 && rng()%2;
            int count=pair?2:2+int(rng()%3);
            set<int> used;
            for (int n=0;n<24 && int(picks.size())<count;++n) {
                double u=random01();
                int i=pair?edges[rng()%edges.size()]:ids[size_t(u*u*ids.size())];
                if (used.insert(edits[i].lane).second) picks.push_back(i);
            }
            if (picks.size()<2 && next<ids.size()) picks={ids[next++]};
        }
        map<int,int> changed;
        string label;
        for (int i:picks) {
            auto &m=edits[i];
            label+=(label.empty()?"":"+")+m.label;
            for (auto [k,v]:m.changes) {
                int &bits=changed.emplace(k,rows[k]).first->second;
                bits=(bits & ~m.lane)|v;
            }
        }
        if (!seen.insert(changed).second) continue;
        miss=0;
        cout << "[\"" << label << "\"";
        for (auto [i,bits]:changed) {
            cout << ",[" << i-1 << ",\"1";
            for (size_t k=0;k<order.size();++k) if (bits&(1<<k)) cout << ',' << order[k];
            cout << "\"]";
        }
        cout << "]\n";
    }
}

// Native event pairs are supplied in route order; never align across a room boundary.
void anchors(const JV &q) {
    int b=q["b"].n, seam=q["seam"].n, hi=q["hi"].n, radius=q["radius"].n;
    for (string kind:{"entered","room"}) for (auto &event:q["events"].a) {
        if (event.a.at(0).s!=kind) continue;
        int r=event.a.at(1).n, old=event.a.at(2).n;
        if (b<=min(r,old) && max(r,old)<=hi && r!=old && abs(r-old)<=radius)
            cout << "[\"" << kind << "\"," << r << ',' << old << "]\n";
    }
    int lo=q["low"].n, end=q["high"].n, best=-1;
    for (int i=lo;i<=end;++i) {
        auto cost=[&](int n){return make_pair(q["gaps"].a.at(n-lo).n,abs(n-b));};
        if (i!=b && (best<0 || cost(i)<cost(best))) best=i;
    }
    if (best>=0) cout << "[\"state\"," << best << ',' << b << "]\n";
    if (seam!=b && lo<=seam && seam<=end) cout << "[\"length\"," << seam << ',' << b << "]\n";
}

int run() {
    try {
        string line;
        while (getline(cin,line)) {
            JV q=jparse(line);
            auto &op=q["op"].s;
            if (op=="anchors") anchors(q);
            else if (op=="groups") {
                vector<int> ids(q["rows"].a.size());
                iota(ids.begin(),ids.end(),0);
                emit(diversify(ids,[&](int i){return q["rows"].a[i].s;}));
            } else if (op=="repair" || op=="timing") {
                RNG rng(static_cast<int64_t>(q["seed"].n));
                if (op=="repair") repair(q,rng); else timing(q,rng);
            } else if (op=="parents") parents(q["rows"].a);
            else if (op=="exports" || op=="full" || op=="rank") rank(op,q["rows"].a);
            else throw invalid_argument("unknown AB policy");
            cout << "null\n" << flush;
        }
        return 0;
    } catch (const exception &e) {
        cerr << "AB policy: " << e.what() << '\n';
        return 2;
    }
}
} // namespace ab_policy
