
import discord
from discord.ext import commands
import os
import sqlite3
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DB_PATH = os.getenv("DB_PATH", "kataeb.db")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


# قاعدة البيانات
def db():
    return sqlite3.connect(DB_PATH)


def setup_database():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                kind TEXT,
                quantity INTEGER,
                channel_id INTEGER,
                status TEXT DEFAULT 'pending',
                created_at TEXT,
                message_id INTEGER
            )
        """)


OWNER_IDS = {
    593054207196790814
}

def is_leader(member):
    return (
        member.id in OWNER_IDS
        or any(role.name == "قائد" for role in member.roles)
    )


# لوحة تسجيل الإنجازات
class StonePanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="تسجيل تجميع الأحجار",
        emoji="⛏️",
        style=discord.ButtonStyle.success,
        custom_id="kataeb:stones"
    )
    async def register(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ReportModal("تجميع الأحجار"))


class CarPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="تسجيل سرقة السيارات",
        emoji="🚗",
        style=discord.ButtonStyle.success,
        custom_id="kataeb:cars"
    )
    async def register(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ReportModal("سرقة السيارات"))


# نافذة تسجيل الإنجاز
class ReportModal(discord.ui.Modal):
    def __init__(self, kind):
        super().__init__(title=f"تسجيل {kind}")
        self.kind = kind

        self.quantity = discord.ui.TextInput(
            label="أدخل الكمية أو عدد السيارات",
            placeholder="مثال: 50",
            max_length=6
        )
        self.add_item(self.quantity)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            quantity = int(self.quantity.value)
            if quantity <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "يرجى إدخال رقم صحيح أكبر من صفر.",
                ephemeral=True
            )
            return

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with db() as con:
            cursor = con.execute("""
                INSERT INTO reports
                (user_id, username, kind, quantity, channel_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                interaction.user.id,
                interaction.user.display_name,
                self.kind,
                quantity,
                interaction.channel_id,
                now
            ))
            report_id = cursor.lastrowid

        embed = discord.Embed(
            title="📋 تسجيل إنجاز جديد",
            color=discord.Color.orange()
        )
        embed.add_field(name="رقم التسجيل", value=f"#{report_id}")
        embed.add_field(name="العضو", value=interaction.user.mention)
        embed.add_field(name="نوع العمل", value=self.kind)
        embed.add_field(name="الكمية", value=str(quantity))
        embed.add_field(name="التاريخ والوقت", value=now, inline=False)
        embed.add_field(name="الحالة", value="⏳ بانتظار اعتماد القائد")

        message = await interaction.channel.send(
            embed=embed,
            view=ReviewView(report_id)
        )

        with db() as con:
            con.execute(
                "UPDATE reports SET message_id=? WHERE id=?",
                (message.id, report_id)
            )

        await interaction.response.send_message(
            f"تم تسجيل إنجازك بنجاح. رقم التسجيل: #{report_id}",
            ephemeral=True
        )


# أزرار اعتماد ورفض التسجيل
class ReviewView(discord.ui.View):
    def __init__(self, report_id):
        super().__init__(timeout=None)
        self.report_id = report_id

        approve = discord.ui.Button(
            label="اعتماد",
            emoji="✅",
            style=discord.ButtonStyle.success,
            custom_id=f"kataeb:approve:{report_id}"
        )
        reject = discord.ui.Button(
            label="رفض",
            emoji="❌",
            style=discord.ButtonStyle.danger,
            custom_id=f"kataeb:reject:{report_id}"
        )

        approve.callback = self.approve_report
        reject.callback = self.reject_report

        self.add_item(approve)
        self.add_item(reject)

    async def process(self, interaction, status, label):
        if not is_leader(interaction.user):
            await interaction.response.send_message(
                "هذه الصلاحية مخصصة لرتبة قائد فقط.",
                ephemeral=True
            )
            return

        with db() as con:
            cursor = con.execute(
                "UPDATE reports SET status=? WHERE id=? AND status='pending'",
                (status, self.report_id)
            )

            if cursor.rowcount == 0:
                await interaction.response.send_message(
                    "هذا التسجيل تمت مراجعته مسبقاً.",
                    ephemeral=True
                )
                return

        embed = interaction.message.embeds[0]
        embed.add_field(
            name="نتيجة المراجعة",
            value=f"{label}\nبواسطة: {interaction.user.mention}",
            inline=False
        )

        await interaction.response.edit_message(
            embed=embed,
            view=None
        )

    async def approve_report(self, interaction):
        await self.process(interaction, "approved", "✅ معتمد")

    async def reject_report(self, interaction):
        await self.process(interaction, "rejected", "❌ مرفوض")


# تشغيل البوت
@bot.event
async def on_ready():
    setup_database()

    bot.add_view(StonePanel())
    bot.add_view(CarPanel())

    with db() as con:
        pending = con.execute(
            "SELECT id, message_id FROM reports WHERE status='pending'"
        ).fetchall()

    for report_id, message_id in pending:
        if message_id:
            bot.add_view(
                ReviewView(report_id),
                message_id=message_id
            )

    print(f"Bot is online: {bot.user}")


# إنشاء اللوحة داخل الروم المطلوب
@bot.command(name="setup_work")
async def setup_work(ctx):
    if not is_leader(ctx.author):
        await ctx.send("هذا الأمر مخصص للقائد فقط.")
        return

    channel_name = ctx.channel.name

    if "تجميع" in channel_name:
        await ctx.send(
            "**⛏️ نظام تجميع الأحجار**\n"
            "اضغط الزر أدناه لتسجيل إنجازك.",
            view=StonePanel()
        )

    elif "سرقة" in channel_name:
        await ctx.send(
            "**🚗 نظام سرقة السيارات**\n"
            "اضغط الزر أدناه لتسجيل إنجازك.",
            view=CarPanel()
        )

    else:
        await ctx.send("استخدم الأمر داخل روم تجميع الأحجار أو سرقة السيارات.")


# إحصائيات الإنجازات المعتمدة

@bot.command(name="stats")
async def stats(ctx):
    with db() as con:
        rows = con.execute("""
            SELECT username, kind, SUM(quantity)
            FROM reports
            WHERE status='approved'
            GROUP BY user_id, kind
            ORDER BY username
        """).fetchall()

    if not rows:
        await ctx.send("لا توجد إنجازات معتمدة حتى الآن.")
        return

    members = {}

    for username, kind, total in rows:
        members.setdefault(username, []).append(
            f"• {kind}: {int(total or 0)}"
        )

    message = "📊 **إحصائيات أعضاء كتائب الموت**\n\n"

    for username, achievements in members.items():
        message += f"👤 **{username}**\n"
        message += "\n".join(achievements) + "\n\n"

    for i in range(0, len(message), 1900):
        await ctx.send(message[i:i+1900])


    if not rows:
        await ctx.send("لا توجد إنجازات معتمدة حتى الآن.")
        return

    embed = discord.Embed(
        title="📊 إحصائيات كتائب الموت",
        color=discord.Color.gold()
    )

    for username, kind, total in rows:
        embed.add_field(
            name=username,
            value=f"{kind}: {total}",
            inline=False
        )

    await ctx.send(embed=embed)


@bot.command()
async def test(ctx):
    await ctx.send("كتائب الموت - البوت يعمل بنجاح.")


if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing!")

bot.run(TOKEN)
