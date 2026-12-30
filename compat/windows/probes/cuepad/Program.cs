using System;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace CuePad
{
    internal static class Program
    {
        private static readonly string Folder = AppDomain.CurrentDomain.BaseDirectory;

        private static string SelectFile(string[] args)
        {
            if (args.Length == 1) return Path.GetFullPath(args[0]);
            using (var dialog = new OpenFileDialog { Filter = "PCM 16-bit WAV|*.wav", Multiselect = false })
                return dialog.ShowDialog() == DialogResult.OK ? dialog.FileName : null;
        }

        [STAThread]
        private static int Main(string[] args)
        {
            bool reference = args.Length == 1 && args[0] == "--reference";
            bool observe = args.Length == 1 && args[0] == "--observe";
            bool lab = reference || observe;
            try
            {
                if (args.Length > 1) return 2;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                string file = lab ? Path.Combine(Folder, "Дорожка 01.wav") : SelectFile(args);
                if (file == null) return 0;
                bool again = File.Exists(Path.ChangeExtension(file, ".marks.txt"));
                string trace = Path.Combine(Folder, again ? "again.tsv" : "first.tsv");
                using (TextWriter log = lab
                    ? new StreamWriter(new FileStream(trace, FileMode.CreateNew, FileAccess.Write),
                                       new UTF8Encoding(false)) { AutoFlush = true }
                    : TextWriter.Null)
                using (var track = new Track(file))
                {
                    log.WriteLine("cuepad\t1\t{0}\t{1}\t{2}\t{3}\t{4}", IntPtr.Size * 8,
                        Type.GetType("Mono.Runtime") == null ? "clr" : "mono", track.Rate, track.Length, track.Hash);
                    using (var form = new CueForm(track, file, log))
                    {
                        if (reference)
                        {
                            // Create the real Form and invoke the same actions without stealing desktop focus.
                            if (form.Handle == IntPtr.Zero) return 3;
                            if (!again)
                            {
                                form.BeginMark();
                                Thread.Sleep(650);
                                form.EndMark();
                                Thread.Sleep(220);
                                form.WriteMarks();
                            }
                        }
                        else Application.Run(form);
                        log.WriteLine("done\t{0}", Environment.ExitCode);
                    }
                }
                return Environment.ExitCode;
            }
            catch (Exception ex)
            {
                if (lab)
                {
                    try
                    {
                        using (var file = new FileStream(Path.Combine(Folder, "failure.txt"), FileMode.CreateNew, FileAccess.Write))
                        using (var writer = new StreamWriter(file))
                            writer.WriteLine("{0}\t{1}\t{2}", ex.GetType().Name, ex.HResult, ex.Message);
                    }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
                else MessageBox.Show(ex.Message, "CuePad", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
