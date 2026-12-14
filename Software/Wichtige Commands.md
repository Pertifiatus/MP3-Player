**I2C Scan:**



i2cdetect -y 1



**Spannung abfragen:**



cd \~/mp3player \&\& python3 max17048.py



**Spannungscount reseten:**



i2cset -y 1 0x36 0x06 0x40 0x00 i



**--Setup--**



Copy Files

scp -i "C:\\Users\\Per Kenner\\.ssh\\id\_ed25519\_mp3player" -r "C:\\Users\\Per Kenner\\Documents\\GitHub\\MP3-Player\\Software" pkenner@192.168.188.108:mp3player



Setup ausführen

cd \~/mp3player \&\& bash setup\_pi.sh



**Unterspannung prüfen:**



vcgencmd get\_throttled



**Mp3 Service neustarten:**



sudo systemctl restart mp3player.service



**Mp3 Service stoppen:**



sudo systemctl stop mp3player.service



**Mp3 Service Logs:**



journalctl -u mp3player.service -f



**Neustart:**



sudo reboot



**Display Pins High:**



for p in 4 6 7 8 10 11 13 24 25 26 27; do pinctrl set $p op dh; done



**Display Pins Low:**



for p in 4 6 7 8 10 11 13 24 25 26 27; do pinctrl set $p op dl; done



**Software aufspielen:**



scp -i \~/.ssh/id\_ed25519\_mp3player -r Software/\* pkenner@192.168.188.81:\~/mp3player/



**SSH Key neugenerieren:**



ssh-keygen -R <host>

ssh-keygen -t ed25519 -f \~/.ssh/id\_ed25519\_mp3player -N "" -C "claude-code@mp3player"

type "C:\\Users\\Per Kenner.ssh\\id\_ed25519\_mp3player.pub" | ssh pkenner@192.168.188.108 "mkdir -p \~/.ssh \&\& cat >> \~/.ssh/authorized\_keys"



**SSH:**



ssh -i \~/.ssh/id\_ed25519\_mp3player pkenner@192.168.188.81

192.168.188.108

192.168.188.81

