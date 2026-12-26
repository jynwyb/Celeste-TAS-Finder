using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Text.Json;
using Celeste;
using Celeste.Mod;
using Microsoft.Xna.Framework;
using Monocle;
using TAS;
using TAS.Input;
using J = System.Text.Json.JsonElement;

namespace FinderBridge;

// This bridge only runs in opt-in, isolated headless workers. Only the game thread
// touches game objects. Each yield returns to CelesteTAS for one real engine tick.
public sealed partial class Bridge : EverestModule {
    const int Pad = 9998;
    const string Root = "FinderRoot";
    const string Checkpoint = "FinderCheckpoint";
    static InputController Tas => Manager.Controller;
    static Level Level => Engine.Scene as Level ?? throw new InvalidOperationException("not in a level");
    static Player? Madeline => (Engine.Scene as Level)?.Tracker.GetEntity<Player>();
    static readonly JsonSerializerOptions Json = new() { MaxDepth = 32 };
    static readonly Dictionary<string, InputFrame> KeyCache = new();
    static readonly FieldInfo Stick = typeof(InputFrame).GetField("StickPosition")!;
    static readonly Type Checker = typeof(Manager).Assembly.GetType("TAS.Tools.SyncChecker", true)!;
    static Type Slots = null!;
    static int First {
        get {
            // A real SaveAndQuitReenter macro can follow the padding. Its
            // parsed length may change once the active save slot is known.
            for(int i=Tas.Inputs.Count-1;i>=Math.Max(Pad-1,Tas.Inputs.Count-512);i--)
                if(Tas.Inputs[i].Frames==Pad) return i+1-Pad;
            return -1;
        }
    }
    static readonly FieldInfo TasStartInfo = typeof(Manager).Assembly
        .GetType("TAS.Input.Commands.MetadataCommands", true)!
        .GetField("TasStartInfo", BindingFlags.Static|BindingFlags.Public|BindingFlags.NonPublic)!;
    static long FileStart;
    static long FileTime => SaveData.Instance.Time-FileStart;
    static int cursor;
    static string current = "";
    static string? checkpoint, activePrefix;
    static string? cleanSlot;
    static string work = "";
    static IEnumerator<InputFrame?>? routine;
    static Socket? listener;

    public override void Load() {
        work = Environment.GetEnvironmentVariable("FINDER_SOCKET_DIR") ?? "";
        if (work.Length == 0 || !Everest.Flags.IsHeadless) return;
        On.Monocle.Engine.Update += Update;
        On.Monocle.Commands.ExecuteCommand += ExecuteCommand;
        On.Celeste.Level.TransitionRoutine += Transition;
        On.Celeste.Player.Die += Die;
        On.Celeste.PlayerCollider.Check += Check;
    }
    public override void Unload() {
        On.Monocle.Engine.Update -= Update;
        On.Monocle.Commands.ExecuteCommand -= ExecuteCommand;
        On.Celeste.Level.TransitionRoutine -= Transition;
        On.Celeste.Player.Die -= Die;
        On.Celeste.PlayerCollider.Check -= Check;
        listener?.Dispose();
    }

    static void ExecuteCommand(On.Monocle.Commands.orig_ExecuteCommand orig, Monocle.Commands self, string command, string[] args) {
        // Historical Core TAS sets hearts before loading the chapter. On a
        // cold worker that command is a no-op until a save has been initialized.
        // Use the game's empty debug slot, not a fixture or the player's save.
        if (command.Equals("hearts", StringComparison.OrdinalIgnoreCase) && SaveData.Instance == null)
            SaveData.InitializeDebugMode(false);
        orig(self, command, args);
    }

    static void Update(On.Monocle.Engine.orig_Update orig, Engine engine, GameTime t) {
        int before = Tas.CurrentFrameInTas;
        orig(engine, t);
        try {
            if (routine == null) {
                if (!Ready()) return;
                Slots = Everest.Modules.First(m => m.Metadata.Name == "SpeedrunTool").GetType().Assembly
                    .GetType("Celeste.Mod.SpeedrunTool.SaveLoad.SaveSlotsManager", true)!;
                routine = Serve().GetEnumerator();
            } else if (before == Tas.CurrentFrameInTas && Manager.Running && waitingInput) {
                // CelesteTAS does not consume controls while a LevelLoader or IO is pending.
                return;
            }
            if (!routine.MoveNext()) { Environment.Exit(0); return; }
            waitingInput = routine.Current != null;
            if (routine.Current is { } input) {
                // Use the native parser, input bindings and virtual button buffers.
                Tas.CurrentFrameInTas = First + cursor++ % (Pad - 2);
                Tas.Inputs[Tas.CurrentFrameInTas] = input;
            }
        } catch (Exception e) {
            Console.Error.WriteLine("[FinderBridge] Fatal " + e);
            Environment.Exit(70);
        }
    }
    static bool waitingInput;
    static bool Ready() => Manager.Running && First > 0 && Tas.CurrentFrameInTas == First &&
                           Engine.Scene is Celeste.Level && !Manager.IsLoading();

    static void Slot(string method, string slot) {
        var ok = Slots.GetMethod(method, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)!
            .Invoke(null, new object[] {slot});
        if (ok is false) throw new InvalidOperationException($"{method}({slot}) failed at {Level.Session.Level}");
    }
    static void Save(string slot) {
        if (slot==Root) {
            if (TasStartInfo.GetValue(null) is not ValueTuple<long,int> start)
                throw new InvalidOperationException("CelesteTAS did not start its file clock");
            FileStart=start.Item1;
        }
        Slot("SaveStateTas",slot);
    }
    static void Restore(string slot) {
        Slot("LoadStateTas",slot);
        wipe=0; cursor = 0;
        Tas.CurrentFrameInTas = First;
        Tas.CurrentFrameInInput = 0;
        Manager.NextState = Manager.CurrState = Manager.State.Running;
    }

    static InputFrame Key(string keys) {
        if (KeyCache.TryGetValue(keys, out var found)) return found;
        var tokens = keys.Split(',', StringSplitOptions.RemoveEmptyEntries);
        var line = "1";
        Vector2? stick = null;
        foreach (var key in tokens) {
            if (key.StartsWith("A:")) {
                var v = key.Split(':');
                var x = float.Parse(v[1], System.Globalization.CultureInfo.InvariantCulture);
                var y = float.Parse(v[2], System.Globalization.CultureInfo.InvariantCulture);
                if (!(Math.Abs(x)<=1 && Math.Abs(y)<=1) || v.Length!=3) throw new FormatException(key);
                stick = new Vector2(x,y);
                line += ",F,0";
            } else line += key switch {
                "J" or "K" or "X" or "Z" or "V" or "G" or "L" or "R" or "U" or "D" or "N" => "," + key,
                "Y" => ",C", "P" => ",S", "C" => tokens.Contains("J") ? "" : ",O",
                "T" => tokens.Contains("N") || tokens.Contains("X") ? "" : ",N",
                "B" when tokens.Contains("X") || tokens.Contains("Y") => "",
                _ => throw new FormatException("Unsupported key " + key)
            };
        }
        if (!InputFrame.TryParse(line, "finder.tas", 1, 1, null, out var input))
            throw new FormatException("Bad controls " + line);
        if (stick.HasValue) Stick.SetValue(input,stick.Value);
        if (KeyCache.Count > 8192) KeyCache.Clear();
        return KeyCache[keys] = input;
    }

    static IEnumerable<InputFrame> Controls(J inputs) {
        int total = 0;
        foreach (var item in inputs.EnumerateArray()) {
            var s = item.GetString()!;
            int split = s.IndexOf(',');
            int n = int.Parse(split<0?s:s[..split]);
            if (n<0 || n>1000000-total) throw new FormatException("Invalid frame count");
            total += n;
            var input = Key(split<0?"":s[(split+1)..]);
            for(int i=0;i<n;i++) yield return input;
        }
    }
    static object Info() => new {
        sid=Level.Session.Area.SID, side=Level.Session.Area.Mode.ToString(),
        room=Level.Session.Level, camera=new[]{Level.Camera.X,Level.Camera.Y},
        cameraOffset=new[]{Level.CameraOffset.X,Level.CameraOffset.Y},
        cameraLockMode=(int)Level.CameraLockMode, cameraUpwardMaxY=Level.CameraUpwardMaxY,
        time=Level.Session.Time, fileTime=FileTime, frame=First
    };

    static IEnumerable<InputFrame?> Serve() {
        current = Path.GetFileNameWithoutExtension(Tas.FilePath);
        Save(Root);
        cleanSlot = Root;
        listener = new Socket(AddressFamily.Unix, SocketType.Stream, ProtocolType.Unspecified);
        string path = Path.Combine(work,"rpc");
        File.Delete(path);
        listener.Bind(new UnixDomainSocketEndPoint(path));
        if (OperatingSystem.IsLinux()) File.SetUnixFileMode(path, (UnixFileMode)438); // 0666 inside a private 0700 directory
        listener.Listen(16);
        Console.WriteLine("[FinderBridge] ready " + current + " " + JsonSerializer.Serialize(Info()));
        while (true) {
            if (!listener.Poll(TimeSpan.FromMinutes(30), SelectMode.SelectRead)) yield break;
            using var socket = listener.Accept();
            using var stream = new NetworkStream(socket);
            using var reader = new StreamReader(stream, Encoding.UTF8, false, 65536, true);
            var line = reader.ReadLine();
            if (line is null) continue;
            object? answer = null;
            using var handler = Handle(line, value=>answer=value).GetEnumerator();
            while (true) {
                try {
                    if (!handler.MoveNext()) break;
                } catch (Exception e) {
                    Console.Error.WriteLine("[FinderBridge] " + e);
                    answer = new {ok=false,error=e.GetBaseException().Message};
                    cleanSlot=null;
                    break;
                }
                yield return handler.Current;
            }
            try {
                JsonSerializer.Serialize(stream,answer,Json);
                stream.WriteByte(10);
            } catch(IOException) { /* an interrupted search closed the client */ }
            if (!Manager.Running) yield break;
        }
    }

    static IEnumerable<InputFrame?> Handle(string line, Action<object> reply) {
        using var doc = JsonDocument.Parse(line);
        var request=doc.RootElement;
        string id=request.GetProperty("id").GetString()!;
        if (id!=current || Engine.Scene is not Celeste.Level) {
            if(cleanSlot!=Root && Engine.Scene is Celeste.Level) Restore(Root);
            if (id.Length!=64 || !id.All(char.IsAsciiHexDigit)) throw new FormatException("Bad start id");
            string file="/boot/"+id+".tas";
            if (!File.Exists(file)) throw new FileNotFoundException(file);
            // A finished playback can still have a pending transition to
            // OverworldLoader. Only during worker teardown, allow neutral
            // frames in the menu until the old scene has actually unloaded.
            // Otherwise a queued console load can be lost to a scene change.
            if (Engine.Scene is not Celeste.Level) {
                var safe=TAS.Input.Commands.SafeCommand.DisallowUnsafeInput;
                try {
                    TAS.Input.Commands.SafeCommand.DisallowUnsafeInput=false;
                    int settle=0;
                    while (Engine.Scene is LevelExit or OverworldLoader or LevelLoader or LevelEnter) {
                        if(++settle>30000) throw new InvalidOperationException("Previous scene did not unload");
                        yield return Key("");
                    }
                    if (Engine.Scene is Overworld) yield return Key("");
                } finally {
                    TAS.Input.Commands.SafeCommand.DisallowUnsafeInput=safe;
                }
            }
            Checker.GetMethod("AddFile")!.Invoke(null, new object[]{file});
            Manager.DisableRun();
            int wait=0;
            do {
                if(++wait>200000) throw new InvalidOperationException("Boot timeout: "+file);
                yield return null;
            } while (!Ready() || Tas.FilePath!=file);
            Save(Root);
            current=id; checkpoint=null; wipe=0; cleanSlot=Root;
        }
        if (request.TryGetProperty("info",out _)) {
            if (cleanSlot!=Root) Restore(Root);
            cleanSlot=Root;
            reply(new {ok=true,info=Info()});
            yield break;
        }
        string slot=Root;
        if(request.TryGetProperty("prefix",out var prefix) && prefix.GetArrayLength()>0) {
            string key=prefix.GetRawText();
            if(checkpoint!=key) {
                if(cleanSlot!=Root) Restore(Root);
                cleanSlot=null;
                foreach(var input in Controls(prefix))
                    foreach(var k in Drive(input)) yield return k;
                if(wipe>0) throw new InvalidOperationException("Cannot snapshot inside a save/quit wipe");
                Save(Checkpoint);
                checkpoint=key;
                cleanSlot=Checkpoint;
            }
            slot=Checkpoint;
        }
        activePrefix=slot==Root?null:checkpoint;
        var results=new List<object>();
        var batch=request.GetProperty("batch");
        if (TrySamplePoints(batch,out var points)) {
            if (cleanSlot!=slot) Restore(slot);
            cleanSlot=null;
            foreach(var k in Run(batch[batch.GetArrayLength()-1],results.Add,points)) yield return k;
            reply(new {ok=true,results});
            yield break;
        }
        foreach(var q in batch.EnumerateArray()) {
            if(Flag(q,"finish") && batch.GetArrayLength()!=1)
                throw new ArgumentException("finish requires a single replay");
            if(cleanSlot!=slot) Restore(slot);
            cleanSlot=null;
            foreach(var k in Run(q, results.Add)) yield return k;
        }
        reply(new {ok=true,results});
    }
}
