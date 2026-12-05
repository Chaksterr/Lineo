-- Calendrier exigé par dbt pour les métriques (une ligne par jour). Technique : Lineo l'ignore.
select cast(range as date) as date_day
from range(date '2018-01-01', date '2019-01-01', interval 1 day)
