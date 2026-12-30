using System;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace CuePad
{
    internal sealed class CueForm : Form
    {
        private readonly Track track;
        private readonly string target;
        private readonly TextWriter log;
        private readonly TextBox title;
        private readonly Button start, pause, save;
        private readonly Timer timer = new Timer { Interval = 30 };
        private readonly Font heading, caption, code;
        private readonly Color ink = Color.FromArgb(29, 42, 63);
        private readonly Color accent = Color.FromArgb(0, 111, 101);
        private readonly Color muted = Color.FromArgb(85, 100, 122);
        private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);
        private int first = -1, last = -1, cursor;
        private string label = "";
        private bool saved;

        public CueForm(Track audio, string file, TextWriter output)
        {
            track = audio;
            target = Path.ChangeExtension(file, ".marks.txt");
            log = output;
            Text = "CuePad";
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(740, 410);
            DoubleBuffered = true;
            BackColor = Color.FromArgb(246, 248, 251);
            Font = new Font("Segoe UI", 10f);
            heading = new Font(Font.FontFamily, 21f, FontStyle.Bold);
            caption = new Font(Font.FontFamily, 10f, FontStyle.Bold);
            code = new Font(FontFamily.GenericMonospace, 15f, FontStyle.Bold);
            AccessibleName = "Редактор временных меток";
            title = new TextBox
            {
                Text = "Вступление", MaxLength = 36, Location = new Point(32, 219),
                Width = 676, AccessibleName = "Название отрывка", TabIndex = 0
            };
            Controls.Add(title);
            start = ActionButton("F5   Начать", 32, 193, 1, BeginMark);
            pause = ActionButton("F6   Пауза", 237, 193, 2, EndMark);
            save = ActionButton("Ctrl+S   Сохранить", 442, 266, 3, WriteMarks);
            timer.Tick += (s, e) => Run(() =>
            {
                cursor = track.Position();
                if (cursor >= track.Length) EndMark();
                Invalidate(new Rectangle(0, 0, ClientSize.Width, 180));
            });
            if (File.Exists(target))
            {
                LoadMarks();
                State("Открыто");
            }
            else State("Готово");
        }

        private Button ActionButton(string text, int x, int w, int index, Action action)
        {
            var button = new Button
            {
                Text = text, Location = new Point(x, 336), Size = new Size(w, 46),
                Font = caption, FlatStyle = FlatStyle.Flat, TabIndex = index
            };
            button.FlatAppearance.BorderSize = 0;
            button.Click += (s, e) => Run(action);
            Controls.Add(button);
            return button;
        }

        private void State(string state)
        {
            Text = "CuePad — " + state;
            title.ReadOnly = first >= 0;
            start.Enabled = first < 0;
            pause.Enabled = first >= 0 && last < 0;
            save.Enabled = !saved && last > first;
            foreach (var b in new[] { start, pause, save })
            {
                b.BackColor = b.Enabled ? accent : Color.FromArgb(225, 231, 238);
                b.ForeColor = b.Enabled ? Color.White : muted;
            }
            Invalidate();
        }

        private void Run(Action operation)
        {
            try { operation(); }
            catch (Exception ex)
            {
                timer.Stop();
                if (log != TextWriter.Null)
                {
                    log.WriteLine("error\t{0}\t{1}", ex.GetType().Name, ex.HResult);
                    Environment.ExitCode = 1;
                    Close();
                }
                else MessageBox.Show(this, ex.Message, "CuePad", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        public void BeginMark()
        {
            if (!start.Enabled) return;
            label = title.Text.Trim();
            if (!ValidLabel(label)) throw new InvalidDataException("Введите название отрывка.");
            first = cursor = track.Start();
            long elapsed = track.Elapsed;
            log.WriteLine("start\t{0}\t{1}", first, elapsed);
            timer.Start();
            State("Воспроизведение");
        }

        public void EndMark()
        {
            if (!pause.Enabled) return;
            timer.Stop();
            last = cursor = track.Pause();
            log.WriteLine("pause\t{0}\t{1}", last, track.Elapsed);
            State("Пауза");
        }

        private static bool ValidLabel(string text)
        {
            if (text.Length < 1 || text.Length > 36) return false;
            foreach (char c in text) if (Char.IsControl(c)) return false;
            return true;
        }

        private string Document()
        {
            return String.Format(CultureInfo.InvariantCulture, "CuePad/1\t{0}\n{1}\t{2}\t{3}\n",
                                 track.Hash, first, last, label);
        }

        public void WriteMarks()
        {
            if (!save.Enabled) return;
            log.WriteLine("hold\t{0}\t{1}", track.Position(), track.Elapsed);
            string staging = target + "." + Guid.NewGuid().ToString("N") + ".tmp";
            using (var file = new FileStream(staging, FileMode.CreateNew, FileAccess.Write))
            {
                byte[] bytes = Utf8.GetBytes(Document());
                file.Write(bytes, 0, bytes.Length);
                file.Flush(true);
            }
            try { File.Move(staging, target); }
            finally { if (File.Exists(staging)) File.Delete(staging); }
            saved = true;
            log.WriteLine("saved\t{0}\t{1}", first, last);
            State("Сохранено");
        }

        private void LoadMarks()
        {
            if (new FileInfo(target).Length > 4096) throw new InvalidDataException("Файл меток слишком велик.");
            string doc = File.ReadAllText(target, Utf8);
            string[] fields = doc.Split('\t', '\n');
            if (fields.Length != 6 || !Int32.TryParse(fields[2], out first) || !Int32.TryParse(fields[3], out last)
                || first < 0 || last <= first || last > track.Length || (first | last) % 4 != 0
                || !ValidLabel(fields[4]))
                throw new InvalidDataException("Неверные метки.");
            label = fields[4];
            if (doc != Document()) throw new InvalidDataException("Метки от другой дорожки.");
            title.Text = label;
            cursor = last;
            saved = true;
            log.WriteLine("opened\t{0}\t{1}", first, last);
        }

        private string Stamp(int value)
        {
            if (value < 0) return "——:——.———";
            int ms = (int)((long)value * 1000 / (4 * track.Rate));
            return String.Format(CultureInfo.InvariantCulture, "{0:00}:{1:00}.{2:000}",
                                 ms / 60000, ms / 1000 % 60, ms % 1000);
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys key)
        {
            if (key == Keys.F5) Run(BeginMark);
            else if (key == Keys.F6) Run(EndMark);
            else if (key == (Keys.Control | Keys.S)) Run(WriteMarks);
            else if (key == Keys.Escape) Close();
            else return base.ProcessCmdKey(ref msg, key);
            return true;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            Graphics g = e.Graphics;
            using (var dark = new SolidBrush(ink))
            using (var calm = new SolidBrush(muted))
            using (var green = new SolidBrush(accent))
            using (var pale = new SolidBrush(Color.FromArgb(216, 225, 236)))
            {
                g.DrawString("CuePad", heading, dark, 28, 17);
                g.DrawString("Метки отрывка", Font, calm, 34, 60);
                g.DrawString(Stamp(cursor), code, green, 557, 29);
                g.FillRectangle(pale, 34, 109, 672, 8);
                int filled = (int)(672L * cursor / track.Length);
                g.FillRectangle(green, 34, 109, filled, 8);
                for (int i = 0; i <= 24; ++i)
                    g.FillRectangle(calm, 34 + i*28, 123, 1, i%4 == 0 ? 9 : 4);
                g.FillRectangle(dark, 33 + filled, 101, 3, 24);
                g.DrawString("00:00.000", Font, calm, 31, 137);
                g.DrawString(Stamp(track.Length), Font, calm, 617, 137);
                g.DrawString("Название отрывка", caption, dark, 29, 189);
                g.DrawString("Вход", Font, calm, 30, 277);
                g.DrawString(Stamp(first), code, dark, 95, 271);
                g.DrawString("Выход", Font, calm, 355, 277);
                g.DrawString(Stamp(last), code, dark, 437, 271);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                timer.Dispose();
                if (heading != null) heading.Dispose();
                if (caption != null) caption.Dispose();
                if (code != null) code.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
