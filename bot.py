import os
import sqlite3
from datetime import datetime

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DB_PATH = os.getenv("DB_PATH", "kataeb.db")

OWNER_IDS = {593054207196790814}
STAFF_ROLE_NAME = "مشرف"
MAIN_ROLE_NAME = "مشرف رئيسي"

LIMITS = {
    "الأحجار": 50,
    "السيارات": 10,
}

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
views_registered = False


def db():
    return sqlite3.connect(DB_PATH)


def setup_database():
    # جدول جديد مستقل؛ لا يحذف أو يغيّر جدول reports القديم.
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS new_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                kind TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                image_url TEXT NOT NULL,
                message_id INTEGER
            )
        """)


def is_staff(member):
    return (
        member.id in OWNER_IDS
        or any(role.name == STAFF_ROLE_NAME for role in getattr(member, "roles", []))
    )


async def ensure_staff_role(guild):
    staff_role = discord.utils.get(guild.roles, name=STAFF_ROLE_NAME)
    if staff_role is None:
        staff_role = await guild.create_role(
            name=STAFF_ROLE_NAME,
            mentionable=False,
            reason="إنشاء رتبة مشرف لبوت كتائب الموت"
        )

    main_role = discord.utils.get(guild.roles, name=MAIN_ROLE_NAME)
    if main_role is None:
        main_role = await guild.create_role(
            name=MAIN_ROLE_NAME,
            permissions=discord.Permissions(manage_roles=True),
            mentionable=False,
            reason="إنشاء رتبة المشرف الرئيسي"
        )
    elif not main_role.permissions.manage_roles:
        await main_role.edit(
            permissions=discord.Permissions(manage_roles=True),
            reason="تفعيل إدارة الرتب للمشرف الرئيسي"
        )

    try:
        if main_role.position <= staff_role.position:
            await main_role.edit(position=staff_role.position + 1)
    except discord.Forbidden:
        print("تعذر ترتيب الرتب: ارفع رتبة البوت أعلى الرتبتين.")

    for owner_id in OWNER_IDS:
        member = guild.get_member(owner_id)
        if member is None:
            try:
                member = await guild.fetch_member(owner_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

        if member:
            try:
                roles_to_add = [
                    role for role in (staff_role, main_role)
                    if role not in member.roles
                ]
                if roles_to_add:
                    await member.add_roles(
                        *roles_to_add,
                        reason="منح رتب المشرف الرئيسي والمشرف"
                    )
            except discord.Forbidden:
                print("تعذر منح الرتب: ارفع رتبة البوت فوق الرتب المطلوبة.")
            except discord.HTTPException as error:
                print(f"تعذر منح الرتب: {error}")


class ReportModal(discord.ui.Modal):
    def __init__(self, kind):
        super().__init__(title=f"تسجيل {kind}", timeout=300)
        self.kind = kind

        self.quantity = discord.ui.TextInput(
            placeholder=f"أدخل رقماً من 1 إلى {LIMITS[kind]}",
            max_length=3
        )
        self.proof = discord.ui.FileUpload(
            custom_id=f"proof_{'stones' if kind == 'الأحجار' else 'cars'}",
            min_values=1,
            max_values=1,
            required=True
        )

        self.add_item(discord.ui.Label(
            text=f"الكمية (1 إلى {LIMITS[kind]})",
            component=self.quantity
        ))
        self.add_item(discord.ui.Label(
            text="صورة الإثبات",
            description="ارفع صورة واضحة تظهر تفاصيل الإنجاز ووقت اللعبة.",
            component=self.proof
        ))

    async def on_submit(self, interaction: discord.Interaction):
        try:
            quantity = int(self.quantity.value)
        except (ValueError, TypeError):
            await interaction.response.send_message(
                "أدخل رقماً صحيحاً فقط.", ephemeral=True
            )
            return

        if quantity < 1 or quantity > LIMITS[self.kind]:
            await interaction.response.send_message(
                f"الكمية المسموحة من 1 إلى {LIMITS[self.kind]} فقط.",
                ephemeral=True
            )
            return

        if not self.proof.values:
            await interaction.response.send_message(
                "يجب إرفاق صورة إثبات قبل الإرسال.", ephemeral=True
            )
            return

        attachment = self.proof.values[0]
        is_image = (
            (attachment.content_type or "").startswith("image/")
            or attachment.filename.lower().endswith(
                (".png", ".jpg", ".jpeg", ".webp", ".gif")
            )
        )
        if not is_image:
            await interaction.response.send_message(
                "الملف المرفق يجب أن يكون صورة (PNG أو JPG أو WEBP أو GIF).",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        channel = interaction.channel
        if channel is None:
            await interaction.followup.send(
                "تعذر العثور على روم التسجيل. حاول مرة أخرى.",
                ephemeral=True
            )
            return

        try:
            uploaded_file = await attachment.to_file()
        except (discord.HTTPException, discord.NotFound, OSError):
            await interaction.followup.send(
                "تعذر استلام الصورة. أعد المحاولة بصورة أخرى.",
                ephemeral=True
            )
            return

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with db() as con:
            cursor = con.execute("""
                INSERT INTO new_reports
                (user_id, username, kind, quantity, channel_id, created_at, status, image_url)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """, (
                interaction.user.id,
                interaction.user.display_name,
                self.kind,
                quantity,
                interaction.channel_id,
                now,
                ""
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
        embed.add_field(name="الحالة", value="⏳ بانتظار اعتماد المشرف", inline=False)
        embed.set_image(url=f"attachment://{uploaded_file.filename}")

        try:
            report_message = await channel.send(
                embed=embed,
                file=uploaded_file,
                view=ReviewView(report_id)
            )
        except discord.Forbidden:
            with db() as con:
                con.execute("DELETE FROM new_reports WHERE id=?", (report_id,))
            await interaction.followup.send(
                "البوت لا يملك صلاحية إرسال التقارير والصور في هذا الروم. "
                "تأكد من صلاحيات Send Messages وAttach Files وEmbed Links.",
                ephemeral=True
            )
            return
        except discord.HTTPException as error:
            with db() as con:
                con.execute("DELETE FROM new_reports WHERE id=?", (report_id,))
            print(f"تعذر نشر التقرير: {error}")
            await interaction.followup.send(
                "حدث خطأ أثناء نشر التقرير. حاول مرة أخرى أو أبلغ المشرف.",
                ephemeral=True
            )
            return

        image_url = (
            report_message.attachments[0].url
            if report_message.attachments else ""
        )
        with db() as con:
            con.execute(
                "UPDATE new_reports SET message_id=?, image_url=? WHERE id=?",
                (report_message.id, image_url, report_id)
            )

        await interaction.followup.send(
            f"تم استلام الصورة وتسجيل العملية برقم #{report_id}. "
            "بانتظار مراجعة المشرف.",
            ephemeral=True
        )


class WorkPanel(discord.ui.View):
    def __init__(self, kind):
        super().__init__(timeout=None)
        self.kind = kind
        button = discord.ui.Button(
            label=f"تسجيل {kind}",
            style=discord.ButtonStyle.primary,
            emoji="⛏️" if kind == "الأحجار" else "🚘",
            custom_id=f"kataeb:register:{kind}"
        )
        button.callback = self.open_modal
        self.add_item(button)

    async def open_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ReportModal(self.kind))


class ReviewView(discord.ui.View):
    def __init__(self, report_id):
        super().__init__(timeout=None)
        self.report_id = report_id

        approve = discord.ui.Button(
            label="قبول",
            style=discord.ButtonStyle.success,
            custom_id=f"kataeb:approve:{report_id}"
        )
        reject = discord.ui.Button(
            label="رفض",
            style=discord.ButtonStyle.danger,
            custom_id=f"kataeb:reject:{report_id}"
        )
        approve.callback = self.approve_report
        reject.callback = self.reject_report
        self.add_item(approve)
        self.add_item(reject)

    async def finish_review(self, interaction, status, label):
        if not is_staff(interaction.user):
            await interaction.response.send_message(
                "هذه الخاصية مخصصة للمشرفين فقط.", ephemeral=True
            )
            return

        with db() as con:
            row = con.execute(
                "SELECT status FROM new_reports WHERE id=?",
                (self.report_id,)
            ).fetchone()

            if not row:
                await interaction.response.send_message(
                    "لم يتم العثور على هذا التسجيل.", ephemeral=True
                )
                return

            if row[0] != "pending":
                await interaction.response.send_message(
                    "تمت مراجعة هذا التسجيل مسبقاً.", ephemeral=True
                )
                return

            con.execute(
                "UPDATE new_reports SET status=? WHERE id=?",
                (status, self.report_id)
            )

        embed = interaction.message.embeds[0]
        embed.set_field_at(
            5,
            name="الحالة",
            value=f"{label} بواسطة {interaction.user.display_name}",
            inline=False
        )
        await interaction.response.edit_message(embed=embed, view=None)

    async def approve_report(self, interaction: discord.Interaction):
        await self.finish_review(interaction, "approved", "✅ مقبول")

    async def reject_report(self, interaction: discord.Interaction):
        await self.finish_review(interaction, "rejected", "❌ مرفوض")


@bot.command(name="setup_work")
async def setup_work(ctx):
    if not is_staff(ctx.author):
        await ctx.send("هذا الأمر مخصص للمشرفين فقط.")
        return

    channel_name = ctx.channel.name
    if "تجميع" in channel_name or "احجار" in channel_name or "أحجار" in channel_name:
        kind = "الأحجار"
    elif "سرقة" in channel_name or "سيارات" in channel_name:
        kind = "السيارات"
    else:
        await ctx.send("استخدم الأمر داخل روم تجميع الأحجار أو سرقة السيارات.")
        return

    await ctx.send(
        f"**لوحة تسجيل {kind}**\nاضغط الزر أدناه لفتح نموذج التسجيل وإرفاق صورة الإثبات.",
        view=WorkPanel(kind)
    )


@bot.command(name="stats")
async def stats(ctx):
    if not is_staff(ctx.author):
        await ctx.send("عرض الإحصائيات مخصص للمشرفين فقط.")
        return

    with db() as con:
        rows = con.execute("""
            SELECT username, kind, SUM(quantity)
            FROM new_reports
            WHERE status='approved'
            GROUP BY user_id, username, kind
            ORDER BY username
        """).fetchall()

    if not rows:
        await ctx.send("لا توجد إنجازات معتمدة في الإحصائيات الجديدة حتى الآن.")
        return

    members = {}
    for username, kind, total in rows:
        members.setdefault(username, {"الأحجار": 0, "السيارات": 0})
        members[username][kind] = int(total or 0)

    lines = ["📊 **إحصائيات كتائب الموت الجديدة**", ""]
    for username, totals in members.items():
        lines.append(f"👤 **{username}**")
        lines.append(f"⛏️ الأحجار: **{totals['الأحجار']}**")
        lines.append(f"🚘 السيارات: **{totals['السيارات']}**")
        lines.append("")

    output = "\n".join(lines)
    for start in range(0, len(output), 1900):
        await ctx.send(output[start:start + 1900])


@bot.event
async def on_ready():
    global views_registered
    setup_database()

    for guild in bot.guilds:
        await ensure_staff_role(guild)

    if not views_registered:
        bot.add_view(WorkPanel("الأحجار"))
        bot.add_view(WorkPanel("السيارات"))

        with db() as con:
            pending = con.execute(
                "SELECT id FROM new_reports WHERE status='pending'"
            ).fetchall()

        for (report_id,) in pending:
            bot.add_view(ReviewView(report_id))

        views_registered = True

    print(f"Bot is online: {bot.user}")


@bot.event
async def on_message(message):
    if message.author.bot:
        return
    await bot.process_commands(message)


if not TOKEN:
    raise RuntimeError("لم يتم العثور على DISCORD_TOKEN في متغيرات Railway.")

bot.run(TOKEN)
