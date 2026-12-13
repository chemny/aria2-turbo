using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;

internal static class RecordCompletion
{
    private static int Main(string[] args)
    {
        if (args.Length != 3 || args[1] != "1" || !File.Exists(args[2]))
            return 0;
        string root = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        string python = Environment.GetEnvironmentVariable("ARIA2_TURBO_PYTHON") ?? "python.exe";
        var start = new ProcessStartInfo(python);
        start.Arguments = Quote(Path.Combine(root, "RecordCompletion.py")) + " " +
            Quote(args[0]) + " " + Quote(args[1]) + " " + Quote(args[2]);
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        using (var child = Process.Start(start))
        {
            child.WaitForExit();
            return child.ExitCode;
        }
    }

    private static string Quote(string value)
    {
        if (value.IndexOf('"') >= 0 || value.EndsWith(@"\", StringComparison.Ordinal))
            throw new ArgumentException("Invalid completion argument");
        return "\"" + value + "\"";
    }
}
